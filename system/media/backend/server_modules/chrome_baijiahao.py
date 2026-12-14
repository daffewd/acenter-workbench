# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.

def _chrome_http_open(req, timeout=5):
    """访问本机 Chrome 调试端口的统一入口：强制直连，绝不走系统 HTTP 代理。

    背景：WorkBuddy shell 启动服务会注入 HTTP_PROXY，把 127.0.0.1:9222 劫持成
    502（代理活着）或 WinError 10061（代理进程没了），所有裸 urlopen 都会遭殃。
    惰性建 opener 并缓存到模块 globals（exec 环境下不能在模块级直接碰 urllib）。
    """
    if "_chrome_no_proxy_opener" not in globals():
        globals()["_chrome_no_proxy_opener"] = urllib.request.build_opener(
            urllib.request.ProxyHandler({}))
    return globals()["_chrome_no_proxy_opener"].open(req, timeout=timeout)


def _bring_window_to_foreground(target_pid, max_wait=4.0):
    """在 Windows 上通过进程 ID 找到窗口并置于前台。"""
    import ctypes
    import ctypes.wintypes as wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    GW_OWNER = 4
    SW_RESTORE = 9

    deadline = time.time() + max_wait
    hwnd_found = None

    while time.time() < deadline:
        results = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def _enum_cb(hwnd, lparam):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value != target_pid:
                return True
            if not user32.IsWindowVisible(hwnd):
                return True
            if user32.GetWindow(hwnd, GW_OWNER) != 0:
                return True
            buf = ctypes.create_unicode_buffer(512)
            if user32.GetWindowTextW(hwnd, buf, 512) > 0:
                results.append(hwnd)
            return True

        user32.EnumWindows(_enum_cb, 0)

        # Chrome 可能有多进程，也搜索所有 chrome.exe 的可见窗口
        if not results:
            all_chrome = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
            def _enum_all_cb(hwnd, lparam):
                if not user32.IsWindowVisible(hwnd):
                    return True
                if user32.GetWindow(hwnd, GW_OWNER) != 0:
                    return True
                buf = ctypes.create_unicode_buffer(512)
                if user32.GetWindowTextW(hwnd, buf, 512) > 0:
                    cls_buf = ctypes.create_unicode_buffer(256)
                    user32.GetClassNameW(hwnd, cls_buf, 256)
                    if "Chrome" in cls_buf.value:
                        all_chrome.append(hwnd)
                return True

            user32.EnumWindows(_enum_all_cb, 0)
            results = all_chrome

        if results:
            hwnd_found = results[-1]
            break
        time.sleep(0.3)

    if not hwnd_found:
        return False

    # AttachThreadInput 技巧：将当前线程输入附加到前台窗口的线程，
    # 绕过 Windows 的前台窗口锁定。
    fg_hwnd = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None)
    our_tid = kernel32.GetCurrentThreadId()

    user32.AttachThreadInput(our_tid, fg_tid, True)
    user32.BringWindowToTop(hwnd_found)
    user32.ShowWindow(hwnd_found, SW_RESTORE)
    user32.SetForegroundWindow(hwnd_found)
    user32.AttachThreadInput(our_tid, fg_tid, False)
    return True


# ── 浏览器打开/关闭统计 + 预约关闭（2026-10-14）─────────────────────────────
# 为什么要做：日志里出现 **132 次 `opened_baijiahao` 对 75 次 `chrome.browser_closed`** ——
# 每发完一篇百家号就把**整个**自动化 Chrome 关掉，下一篇再冷启动一遍（Popen + 等端口
# 3~6 秒，偶发还要 wmic + taskkill + sleep 2）。同一批 queue 520/521/522 连发三篇
# = 三次冷启动 + 三次关闭 + 两次 kill_existing，全是白花的。
# 这里做两件事：① 把「打开」按原因分类计数并暴露给 /api/chrome/stats；
# ② 发布完成后只**预约**关闭，期间来了新的打开请求就取消，让连续发布复用同一实例。
CHROME_OPEN_STATS_LOCK = threading.Lock()
CHROME_OPEN_STATS = {
    "total": 0,
    "by_mode": {},          # new_tab（端口通，直接建标签）/ cold_start（整个冷启动）
    "by_host": {},
    "opens": [],            # 最近若干条明细，用来回答「到底是谁在反复开」
    "scheduled_close": 0,
    "cancelled_close": 0,   # 因为来了新的打开请求而被取消掉的「延迟关闭」
    "closed": 0,
    "kill_existing": 0,
    "started_at": datetime.datetime.now().isoformat(timespec="seconds"),
}
CHROME_OPEN_STATS_HISTORY = 40      # opens 里保留最近多少条

# 待执行的关闭句柄。同一时刻只保留一个。
CHROME_CLOSE_TIMER = {"timer": None, "reason": None, "due_at": None}
CHROME_CLOSE_IDLE_SECONDS = 300.0   # 默认空闲 5 分钟后才真正关浏览器


def _chrome_stats_note_open(mode, url):
    """记一次「打开浏览器」。mode: new_tab / cold_start。"""
    host = ""
    try:
        host = re.sub(r"^https?://", "", str(url or "")).split("/")[0]
    except Exception:
        host = ""
    detail = {"at": datetime.datetime.now().isoformat(timespec="seconds"),
              "mode": mode, "url": str(url or "")[:160]}
    with CHROME_OPEN_STATS_LOCK:
        CHROME_OPEN_STATS["total"] += 1
        CHROME_OPEN_STATS["by_mode"][mode] = CHROME_OPEN_STATS["by_mode"].get(mode, 0) + 1
        if host:
            CHROME_OPEN_STATS["by_host"][host] = CHROME_OPEN_STATS["by_host"].get(host, 0) + 1
        CHROME_OPEN_STATS["opens"].append(detail)
        del CHROME_OPEN_STATS["opens"][:-CHROME_OPEN_STATS_HISTORY]
        CHROME_OPEN_STATS["last_open"] = detail
        CHROME_OPEN_STATS["last_mode"] = mode
        total = CHROME_OPEN_STATS["total"]
    return detail, total


def chrome_cancel_scheduled_close():
    """取消待执行的「延迟关闭」（有新的打开请求时调用）。返回是否真的取消了一个。"""
    with CHROME_OPEN_STATS_LOCK:
        timer = CHROME_CLOSE_TIMER.get("timer")
        if not timer:
            return False
        try:
            timer.cancel()
        except Exception:
            pass
        CHROME_CLOSE_TIMER["timer"] = None
        CHROME_CLOSE_TIMER["due_at"] = None
        CHROME_OPEN_STATS["cancelled_close"] += 1
    app_log("info", "chrome.close_cancelled", reason="new_open_request")
    return True


def _chrome_run_scheduled_close():
    with CHROME_OPEN_STATS_LOCK:
        reason = CHROME_CLOSE_TIMER.get("reason") or "publish_complete"
        CHROME_CLOSE_TIMER["timer"] = None
        CHROME_CLOSE_TIMER["due_at"] = None
    app_log("info", "chrome.close_fired", reason=reason)
    try:
        close_chrome_browser(reason=reason, delay=0.0)
    except Exception as exc:
        app_log("warn", "chrome.close_failed", reason=reason, error=str(exc)[:160])


def schedule_close_chrome_browser(reason="publish_complete", idle=None):
    """发布完成后**预约**关闭浏览器，而不是立刻关。

    说明:
        立刻关的代价一直被低估：75 次 `browser_closed` 之后紧接着就是一轮冷启动，
        而 daily_pipeline 常常连着发好几篇、篇间隔不到一分钟 —— 每篇都关就等于
        每篇都冷启动，还顺带把别的平台（微信/头条）正开着的页面一起关掉。
        改成「预约 + 可被新请求取消」之后，连续发布全程复用一个实例，
        真正空下来（默认 5 分钟）才关，窗口也不会一直挡在用户面前。

    参数:
        reason: 关闭原因，写进日志。
        idle: 空闲多少秒后关闭；None 用 CHROME_CLOSE_IDLE_SECONDS。

    返回值:
        dict，含 scheduled、idle、due_at、reason。
    """
    wait = CHROME_CLOSE_IDLE_SECONDS if idle is None else float(idle)
    chrome_cancel_scheduled_close()      # 只保留一个待关闭
    timer = threading.Timer(wait, _chrome_run_scheduled_close)
    timer.daemon = True
    due_at = (datetime.datetime.now() + datetime.timedelta(seconds=wait)).isoformat(timespec="seconds")
    with CHROME_OPEN_STATS_LOCK:
        CHROME_CLOSE_TIMER["timer"] = timer
        CHROME_CLOSE_TIMER["reason"] = reason
        CHROME_CLOSE_TIMER["due_at"] = due_at
        CHROME_OPEN_STATS["scheduled_close"] += 1
    timer.start()
    app_log("info", "chrome.close_scheduled", reason=reason, idle=wait, due_at=due_at)
    return {"ok": True, "scheduled": True, "idle": wait, "due_at": due_at, "reason": reason}


def chrome_open_stats():
    """浏览器打开/关闭的累计计数（供 GET /api/chrome/stats）。"""
    with CHROME_OPEN_STATS_LOCK:
        snap = json.loads(json.dumps(CHROME_OPEN_STATS, ensure_ascii=False, default=str))
        snap["close_pending"] = bool(CHROME_CLOSE_TIMER.get("timer"))
        snap["close_due_at"] = CHROME_CLOSE_TIMER.get("due_at")
        snap["close_reason"] = CHROME_CLOSE_TIMER.get("reason")
    snap["close_idle_seconds"] = CHROME_CLOSE_IDLE_SECONDS
    snap["net_opens"] = snap["total"] - snap["closed"]
    return snap


def _chrome_url_host(url):
    """从 URL 里抽出主机名（小写、去掉端口/用户信息），用来判断「是不是同一个站点的标签页」。"""
    try:
        host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", str(url or "")).split("/")[0]
        host = host.split("@")[-1].split(":")[0]
        return host.lower()
    except Exception:
        return ""


def _chrome_focus_target(browser_ws, base, target_id):
    """把指定标签页的窗口恢复出来并提到前台（扫码/操作要能直接看见）。"""
    # 窗口可能被最小化，顺手恢复出来
    try:
        win = send_chrome_command(browser_ws, "Browser.getWindowForTarget",
                                  {"targetId": target_id}, timeout=5)
        window_id = (win.get("result") or {}).get("windowId")
        if window_id:
            send_chrome_command(browser_ws, "Browser.setWindowBounds",
                                {"windowId": window_id, "bounds": {"windowState": "normal"}},
                                timeout=5)
    except Exception:
        pass
    try:
        _chrome_http_open(base + "/json/activate/" + target_id, timeout=3).read()
    except Exception:
        pass


def _open_tab_fast(url, reuse_host=False):
    """专用 Chrome 已在运行时的快路径：开标签（或复用同站点已有标签）并把窗口带到前面。

    原来不管 Chrome 在不在跑，每次都要 Popen 一个 chrome.exe，再轮询最多 15 秒等调试端口
    （端口探测失败时还会跑 wmic + taskkill + sleep 2），点一次「登录」就卡好几秒。
    已经在跑的情况下这些全都不必要：走 CDP 建标签是毫秒级的。

    reuse_host=True 时先找「同一站点已打开的标签页」，把它导航到目标地址再提到前台，
    而不是新开一个。发布路径专用：一篇文章要经过「重试 + 换封面来源 + 延迟重发」多次
    open_publish_page，每次都新开标签 → 同站点标签越堆越多（日志里同一篇稿 publish_start
    连打 3 次 = 3 个 mp.weixin.qq.com 标签，最上面那个还不是编辑器页，容易挑错页）。
    导航而非切过去：状态等于新开标签，不会残留上一步的半成品页面。

    异常:
        RuntimeError / OSError: 调试端口不可用或建标签失败，由调用方退回冷启动路径。
    """
    base = "http://127.0.0.1:%d" % CHROME_REMOTE_DEBUGGING_PORT
    with _chrome_http_open(base + "/json/version", timeout=3) as resp:
        ver = json.loads(resp.read().decode("utf-8"))
    browser_ws = ver.get("webSocketDebuggerUrl")
    if not browser_ws:
        raise RuntimeError("调试端口未返回 browser 级 WebSocket 地址")

    if reuse_host:
        want = _chrome_url_host(url)
        if want:
            try:
                for page in get_chrome_pages():
                    if page.get("type") != "page" or _chrome_url_host(page.get("url")) != want:
                        continue
                    target_id, page_ws = page.get("id"), page.get("webSocketDebuggerUrl")
                    if not target_id or not page_ws:
                        continue
                    try:
                        send_chrome_command(page_ws, "Page.navigate", {"url": url}, timeout=10)
                    except Exception:
                        continue          # 这个标签导航不了就再找下一个，别打断建标签
                    _chrome_focus_target(browser_ws, base, target_id)
                    return {"target_id": target_id, "reused": True, "url": url}
            except Exception:
                pass                      # 列标签失败就当没有可复用的，继续走新建

    # 新版 Chrome 的 /json/new 只认 PUT，这里直接走 CDP，省掉协议兼容判断
    created = send_chrome_command(browser_ws, "Target.createTarget", {"url": url}, timeout=10)
    target_id = (created.get("result") or {}).get("targetId")
    if not target_id:
        raise RuntimeError("Target.createTarget 未返回 targetId")
    _chrome_focus_target(browser_ws, base, target_id)
    return {"target_id": target_id, "reused": False, "url": url}


def open_in_chrome(url, reuse_host=False):
    """
    用本机 Google Chrome 打开指定页面，并复用项目专用用户数据目录保存登录态。

    参数:
        url: 需要打开的页面地址。
        reuse_host: True 时若已有同站点标签页则复用它（导航到 url），不新开。默认 False，
            只有发布路径（open_publish_page）才开启——discovery/analytics 等确实要一次开多页。

    返回值:
        dict，包含 ok、browser、url、user_data_dir、open_mode 字段。

    异常:
        RuntimeError: 当系统无法启动 Google Chrome 时抛出。
    """
    os.makedirs(CHROME_USER_DATA_DIR, exist_ok=True)
    # 任何一次打开都算「还要继续用浏览器」→ 取消上一轮预约的延迟关闭。
    # 连续发布（同一批 queue 520/521/522）因此共用同一个实例，不再篇篇冷启动。
    chrome_cancel_scheduled_close()

    # 快路径：专用 Chrome 已在跑就直接开/复用标签，别再走一遍冷启动
    try:
        open_detail = _open_tab_fast(url, reuse_host=reuse_host)
        mode = "reuse_tab" if (open_detail or {}).get("reused") else "new_tab"
        _detail, total = _chrome_stats_note_open(mode, url)
        app_log("info", "chrome.open", mode=mode, url=url, total=total)
        return {
            "ok": True,
            "browser": "Google Chrome",
            "url": url,
            "user_data_dir": CHROME_USER_DATA_DIR,
            "remote_debugging_port": CHROME_REMOTE_DEBUGGING_PORT,
            "reused": True,
            "open_mode": mode,
        }
    except Exception:
        pass                       # 端口不通或建标签失败，退回下面的冷启动

    def find_chrome_binary():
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

    chrome_binary = find_chrome_binary()

    chrome_args = [
        chrome_binary,
        "--user-data-dir=" + CHROME_USER_DATA_DIR,
        "--remote-debugging-port=%d" % CHROME_REMOTE_DEBUGGING_PORT,
        "--remote-allow-origins=*",
        "--disable-blink-features=AutomationControlled",
        "--new-window",
        "--no-first-run",
        "--no-default-browser-check",
        url,
    ]

    def _result():
        # 走到这里说明真做了一次完整冷启动（Popen + 等端口）。单独计一类，
        # 这样 /api/chrome/stats 里 cold_start 的占比就能直接量出浪费有多大。
        _detail, total = _chrome_stats_note_open("cold_start", url)
        app_log("info", "chrome.open", mode="cold_start", url=url, total=total)
        return {
            "ok": True,
            "browser": "Google Chrome",
            "url": url,
            "user_data_dir": CHROME_USER_DATA_DIR,
            "remote_debugging_port": CHROME_REMOTE_DEBUGGING_PORT,
            "reused": False,
            "open_mode": "cold_start",
        }

    def _launch():
        try:
            proc = subprocess.Popen(chrome_args, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise RuntimeError("无法启动 Google Chrome，请确认已安装谷歌浏览器") from exc
        # Windows 下 Chrome 新窗口可能不会自动置顶，用 ctypes 调用 Windows API 提到前台
        if os.name == "nt":
            try:
                _bring_window_to_foreground(proc.pid)
            except Exception:
                pass
        return proc

    def _wait_port(seconds):
        """等调试端口就绪。首轮只等 0.2 秒再逐步退避——原来固定 0.8 秒一轮，
        而 Chrome 冷启动常常 1 秒内就通了，白等半秒多。"""
        wait, deadline = 0.2, time.time() + seconds
        while time.time() < deadline:
            try:
                get_chrome_pages()
                return True
            except RuntimeError:
                time.sleep(wait)
                wait = min(wait * 1.5, 1.0)
        return False

    # 先直接冷启动。原来这里会无条件跑一遍 wmic 查“占着本 profile 的残留 chrome”
    # （wmic 自身启动就要 1~2 秒，还跟着 sleep 2），而绝大多数情况并没有残留——
    # 现在改成端口迟迟不通时才去清理。
    proc = _launch()
    if _wait_port(6):
        return _result()

    # 6 秒还没通：可能真有残留 Chrome 占着这个 profile 但没开调试端口，清掉再试一次。
    # 注意：只杀命令行里带本项目 profile 的进程，不能 taskkill /F /IM chrome.exe，
    # 否则会把用户自己正在浏览的 Chrome 一起干掉。
    if os.name == "nt":
        app_log("warn", "chrome.kill_existing", reason="debug_port_unavailable")
        with CHROME_OPEN_STATS_LOCK:
            CHROME_OPEN_STATS["kill_existing"] += 1
        try:
            wmic_out = subprocess.check_output(
                ["wmic", "process", "where", "name='chrome.exe'", "get", "ProcessId,CommandLine"],
                stderr=subprocess.DEVNULL,
                creationflags=0x08000000,
            ).decode("utf-8", errors="ignore")
            profile_marker = CHROME_USER_DATA_DIR.lower().replace("/", "\\")
            killed_any = False
            for line in wmic_out.splitlines():
                if profile_marker.lower() in line.lower():
                    parts = line.strip().split()
                    if parts:
                        pid = parts[-1]
                        if pid.isdigit():
                            subprocess.call(["taskkill", "/F", "/PID", pid],
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                            killed_any = True
            time.sleep(2 if killed_any else 0.5)
        except Exception:
            time.sleep(1)
        proc = _launch()
        if _wait_port(12):
            return _result()

    try:
        proc.kill()
    except Exception:
        pass
    raise RuntimeError(
        "Chrome 调试端口 %d 启动超时。"
        "请先关闭所有 Chrome 窗口，然后重新尝试；"
        "或手动打开 Chrome（使用用户数据目录: %s），并确保已启用远程调试端口。"
        % (CHROME_REMOTE_DEBUGGING_PORT, CHROME_USER_DATA_DIR)
    )


def send_chrome_command(websocket_url, method, params=None, timeout=30):
    """
    通过 Chrome DevTools Protocol 向指定页面发送命令。

    参数:
        websocket_url: 页面调试 WebSocket 地址。
        method: CDP 方法名。
        params: CDP 方法参数，可为空。
        timeout: WebSocket 等待秒数，长流程（如 AI 封图）可传更大值。

    返回值:
        dict，CDP 返回的完整响应。

    异常:
        RuntimeError: WebSocket 连接或 CDP 命令失败时抛出。
    """
    try:
        import websocket
        ws = websocket.create_connection(websocket_url, timeout=timeout)
        payload = {"id": 1, "method": method, "params": params or {}}
        ws.send(json.dumps(payload))
        while True:
            response = json.loads(ws.recv())
            if response.get("id") == 1:
                ws.close()
                if "error" in response:
                    raise RuntimeError(response["error"].get("message", "CDP 命令执行失败"))
                return response
    except Exception as exc:
        raise RuntimeError("Chrome 调试命令失败: " + str(exc))


def send_chrome_commands(websocket_url, calls, timeout=30, raise_on_error=False):
    """
    在同一条 CDP 连接上按顺序发送多条命令。

    DOM 的 nodeId 只在创建它的会话内有效，跳连接复用会报
    "Could not find node with given id"，因此 getDocument / querySelector /
    setFileInputFiles 这类有依赖关系的调用必须共用一条连接。

    参数:
        websocket_url: 页面调试 WebSocket 地址。
        calls: 列表，每项为 (method, params)，也可为可调用对象
            fn(已有响应列表) -> (method, params)，用于引用上一步结果。
        timeout: 单条命令等待秒数。
        raise_on_error: True 时任一命令出错立即抛异常；
            False 时把错误原样放进返回列表，由调用方判断。

    返回值:
        list，与 calls 等长的 CDP 响应字典。

    异常:
        RuntimeError: 连接失败，或 raise_on_error=True 且命令返回 error 时抛出。
    """
    try:
        import websocket
        ws = websocket.create_connection(websocket_url, timeout=timeout)
    except Exception as exc:
        raise RuntimeError("Chrome 调试连接失败: " + str(exc))
    responses = []
    try:
        for index, item in enumerate(calls, start=1):
            method, params = item(responses) if callable(item) else item
            ws.send(json.dumps({"id": index, "method": method, "params": params or {}}))
            while True:
                response = json.loads(ws.recv())
                if response.get("id") != index:
                    continue
                if "error" in response and raise_on_error:
                    raise RuntimeError("%s: %s" % (method, response["error"].get("message", "CDP 命令执行失败")))
                responses.append(response)
                break
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError("Chrome 调试命令失败: " + str(exc))
    finally:
        try:
            ws.close()
        except Exception:
            pass
    return responses


def get_chrome_pages():
    """
    获取当前 Chrome 调试端口暴露的页面列表。

    参数:
        无。

    返回值:
        list，Chrome DevTools 页面元信息列表。

    异常:
        RuntimeError: 调试端口不可访问或返回异常时抛出。
    """
    url = "http://127.0.0.1:%d/json" % CHROME_REMOTE_DEBUGGING_PORT
    # 本机调试端口不走系统 HTTP 代理（环境注入 HTTP_PROXY 时会把 127.0.0.1 劫持成 502）
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError("无法连接 Chrome 调试端口，请先重新打开发布页: " + str(exc))


def close_chrome_page(page, reason="publish_complete", delay=2.0):
    """
    通过 Chrome 调试端口关闭指定标签页；失败只记录日志，不影响发布主流程。
    """
    if not page or not page.get("id"):
        return {"ok": False, "reason": "missing_page_id"}
    if delay:
        time.sleep(delay)
    page_id = page.get("id")
    url = page.get("url", "")
    try:
        close_url = "http://127.0.0.1:%d/json/close/%s" % (CHROME_REMOTE_DEBUGGING_PORT, page_id)
        _chrome_http_open(close_url, timeout=3).read()
        app_log("info", "chrome.page_closed", reason=reason, url=url)
        return {"ok": True, "reason": reason, "url": url, "page_id": page_id}
    except Exception as exc:
        app_log("warn", "chrome.page_close_failed", reason=reason, url=url, error=str(exc))
        return {"ok": False, "reason": reason, "url": url, "page_id": page_id, "error": str(exc)}


def close_chrome_browser(reason="publish_complete", delay=0.0):
    """
    关掉整个自动化 Chrome，而不只是当前标签页。

    发布核实完之后浏览器就没用了：窗口一直挡在用户面前，下次发布又可能
    拿到失效的旧句柄。走 CDP 的 Browser.close 让它正常退出并落盘 profile，
    登录态不会丢，下次 open_in_chrome 冷启动直接复用。

    参数:
        reason: 关闭原因，写进日志便于排查。
        delay: 关闭前等待秒数，留给页面把最后的请求发完。

    返回值:
        dict，包含 ok、reason、via 与（回落路径下）关掉的标签页数。

    异常:
        无；关不掉只记日志，不影响已成功的发布结果。
    """
    if delay:
        time.sleep(delay)
    base = "http://127.0.0.1:%d" % CHROME_REMOTE_DEBUGGING_PORT
    try:
        with _chrome_http_open(base + "/json/version", timeout=3) as resp:
            ver = json.loads(resp.read().decode("utf-8"))
        browser_ws = ver.get("webSocketDebuggerUrl")
        if not browser_ws:
            raise RuntimeError("调试端口未返回 browser 级 WebSocket 地址")
        send_chrome_command(browser_ws, "Browser.close", {}, timeout=10)
        app_log("info", "chrome.browser_closed", reason=reason)
        with CHROME_OPEN_STATS_LOCK:
            CHROME_OPEN_STATS["closed"] += 1
        return {"ok": True, "reason": reason, "via": "cdp"}
    except Exception as exc:
        app_log("warn", "chrome.browser_close_failed", reason=reason, error=str(exc))
    # CDP 关不掉就逐个关标签页：最后一个标签关掉时 Chrome 自己会退出
    closed = 0
    try:
        for page in get_chrome_pages():
            if page.get("type") == "page" and page.get("id"):
                if close_chrome_page(page, reason=reason, delay=0).get("ok"):
                    closed += 1
    except RuntimeError as exc:
        app_log("warn", "chrome.browser_close_tabs_failed", reason=reason, error=str(exc))
    return {"ok": closed > 0, "reason": reason, "via": "close_tabs", "closed_pages": closed}


def wait_for_chrome_debug_port(timeout=15):
    """
    等待 Chrome 远程调试端口可用。刚启动 Chrome 时 9222 可能需要几秒才开始监听。
    """
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        try:
            pages = get_chrome_pages()
            return pages
        except RuntimeError as exc:
            last_error = exc
            time.sleep(0.5)
    raise RuntimeError(str(last_error or "Chrome 调试端口启动超时"))


def click_text_in_chrome_page(text, url_keyword=None):
    """
    在 Chrome 页面中查找指定文本元素，并模拟鼠标点击其中心点。

    参数:
        text: 要点击的可见文本，例如“图文”。
        url_keyword: 页面 URL 关键字，用于优先选择目标标签页，可为空。

    返回值:
        dict，包含点击坐标、页面标题和 URL。

    异常:
        RuntimeError: 未找到页面、元素或点击失败时抛出。
    """
    pages = [p for p in get_chrome_pages() if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
    if url_keyword:
        matched = [p for p in pages if url_keyword in p.get("url", "")]
        pages = matched or pages
    if not pages:
        raise RuntimeError("没有可控制的 Chrome 页面")

    return _click_text_on_page(pages[0], text)


def _click_text_on_page(page, text):
    """
    在指定 Chrome 标签页内查找文本并模拟鼠标点击其中心点。

    参数:
        page: Chrome DevTools 页面元信息。
        text: 要点击的可见文本。

    返回值:
        dict，包含点击坐标、页面标题和 URL。

    异常:
        RuntimeError: 元素查找或点击失败时抛出。
    """
    expression = """
    (() => {
      const targetText = %s;
      const candidates = Array.from(document.querySelectorAll('button,a,div,span,li,p'));
      const el = candidates.find(node => (node.innerText || node.textContent || '').trim() === targetText)
        || candidates.find(node => (node.innerText || node.textContent || '').trim().includes(targetText));
      if (!el) return null;
      el.scrollIntoView({block: 'center', inline: 'center'});
      const rect = el.getBoundingClientRect();
      return {x: rect.left + rect.width / 2, y: rect.top + rect.height / 2, text: (el.innerText || el.textContent || '').trim()};
    })()
    """ % json.dumps(text)
    result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": expression,
        "returnByValue": True,
        "awaitPromise": True,
    })
    value = result.get("result", {}).get("result", {}).get("value")
    if not value:
        raise RuntimeError("未在页面找到可点击文本: " + text)

    x = value["x"]
    y = value["y"]
    for event_type in ("mouseMoved", "mousePressed", "mouseReleased"):
        params = {"type": event_type, "x": x, "y": y, "button": "left", "clickCount": 1}
        if event_type == "mousePressed":
            params["buttons"] = 1
        send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", params)
        time.sleep(0.08)

    return {"ok": True, "title": page.get("title"), "url": page.get("url"), "clicked_text": value.get("text"), "x": x, "y": y}


def _click_baijiahao_plus_on_page(page):
    """
    在百家号工作台点击左侧发布 + 号。

    参数:
        page: Chrome DevTools 页面元信息。

    返回值:
        dict，包含点击坐标、页面标题和 URL。

    异常:
        RuntimeError: 找不到可点击的 + 号时抛出。
    """
    expression = """
    (() => {
      const visible = el => {
        const r = el.getBoundingClientRect();
        const style = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
      };
      const nodes = Array.from(document.querySelectorAll('button,a,div,span,[role="button"]'));
      const scored = nodes.map(el => {
        const r = el.getBoundingClientRect();
        const text = (el.innerText || el.textContent || '').trim();
        const aria = el.getAttribute('aria-label') || '';
        const title = el.getAttribute('title') || '';
        const cls = String(el.className || '');
        const descriptor = [text, aria, title, cls].join(' ');
        let score = 0;
        if (!visible(el)) return null;
        if (r.left > 260 || r.top < 40 || r.top > window.innerHeight - 40) return null;
        if (text === '+' || text === '＋') score += 100;
        if (/^发布作品$|^发作品$|^发布$|^发文$|^写文章$|^创作$/.test(text)) score += 90;
        if (/发布|创作|新建|add|plus|create|publish/i.test(descriptor)) score += 40;
        if (r.width >= 18 && r.width <= 80 && r.height >= 18 && r.height <= 80) score += 20;
        if (r.left < 120) score += 45;
        if (r.left < 80) score += 25;
        if (r.top > 160) score += 10;
        if (/发布图文|发布视频|发布动态|发布文章/.test(text)) score -= 80;
        return {el, score, text, x: r.left + r.width / 2, y: r.top + r.height / 2, top: Math.round(r.top), left: Math.round(r.left)};
      }).filter(Boolean).sort((a, b) => b.score - a.score || a.left - b.left || b.top - a.top);
      const hit = scored.find(v => v.score >= 55);
      if (!hit) return null;
      hit.el.scrollIntoView({block: 'center', inline: 'center'});
      const r2 = hit.el.getBoundingClientRect();
      return {x: r2.left + r2.width / 2, y: r2.top + r2.height / 2, text: hit.text || '+', score: hit.score, top: Math.round(r2.top), left: Math.round(r2.left)};
    })()
    """
    result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": expression,
        "returnByValue": True,
        "awaitPromise": True,
    })
    value = result.get("result", {}).get("result", {}).get("value")
    if not value:
        raise RuntimeError("未在页面左侧栏找到发布 + 号")
    x = value["x"]
    y = value["y"]
    for event_type in ("mouseMoved", "mousePressed", "mouseReleased"):
        params = {"type": event_type, "x": x, "y": y, "button": "left", "clickCount": 1}
        if event_type == "mousePressed":
            params["buttons"] = 1
        send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", params)
        time.sleep(0.08)
    return {"ok": True, "title": page.get("title"), "url": page.get("url"), "clicked_text": value.get("text"), "x": x, "y": y}


def _baijiahao_left_plus_candidates(page):
    """
    获取百家号左侧栏发布 + 号候选坐标。包含 DOM 候选和固定坐标兜底。
    """
    expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const style = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && style.visibility !== 'hidden' && style.display !== 'none' && style.opacity !== '0';
      };
      const textOf = el => String((el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label') || '') || '').trim().replace(/\\s+/g, ' ');
      const nodes = Array.from(document.querySelectorAll('button,a,div,span,i,svg,use,[role="button"],[class*="plus"],[class*="add"],[class*="create"],[class*="publish"]'));
      const candidates = nodes.map((el, idx) => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        if (r.left > 300 || r.right < 0 || r.top < 30 || r.top > window.innerHeight - 30) return null;
        const t = textOf(el);
        const cls = String(el.className || '');
        const href = el.getAttribute('href') || '';
        const desc = [t, el.id || '', cls, el.getAttribute('aria-label') || '', el.getAttribute('title') || '', href].join(' ');
        let score = 0;
        if (t === '+' || t === '＋') score += 170;
        if (/^发布作品$|^发作品$|^发布$|^发文$|^写文章$|^创作$/.test(t)) score += 150;
        if (/发布|创作|新建|创建|add|plus|create|publish/i.test(desc)) score += 80;
        if (/icon|svg|btn|button/i.test(desc)) score += 20;
        if (r.width >= 16 && r.width <= 96 && r.height >= 16 && r.height <= 96) score += 45;
        if (r.left < 92) score += 80;
        else if (r.left < 150) score += 45;
        else if (r.left < 230) score += 18;
        if (r.top > 70 && r.top < 360) score += 30;
        if (/首页|内容管理|数据|收益|设置|消息|客服|搜索|登录|退出/.test(t)) score -= 110;
        if (/图文|视频|动态/.test(t)) score -= 60;
        if (/发布图文|发布视频|发布动态|发布文章/.test(t)) score -= 80;
        const clickable = el.closest('button,a,[role="button"],div') || el;
        const cr = clickable.getBoundingClientRect();
        return {
          idx,
          text: t.slice(0, 40),
          score,
          x: Math.round(cr.left + cr.width / 2),
          y: Math.round(cr.top + cr.height / 2),
          top: Math.round(cr.top),
          left: Math.round(cr.left),
          w: Math.round(cr.width),
          h: Math.round(cr.height),
          tag: clickable.tagName,
          cls: String(clickable.className || '').slice(0, 80),
        };
      }).filter(Boolean).sort((a, b) => b.score - a.score || a.left - b.left || a.top - b.top);
      const fallbackYs = [92, 124, 156, 188, 220, 252, 284, 316];
      const fallbacks = [];
      for (const x of [38, 52, 68, 86, 112, 142]) {
        for (const y of fallbackYs) {
          if (x < window.innerWidth && y < window.innerHeight) {
            fallbacks.push({text:'coordinate-fallback', score:35, x, y, top:y, left:x, w:0, h:0, tag:'POINT', cls:''});
          }
        }
      }
      return candidates.concat(fallbacks).slice(0, 40);
    })()
    """
    result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": expression,
        "returnByValue": True,
        "awaitPromise": True,
    }, timeout=20)
    return result.get("result", {}).get("result", {}).get("value") or []


def _click_baijiahao_graphic_after_plus(page, risk_level="balanced", timeout=4.0):
    """悬停左侧 + 后，等待并点击弹出菜单里的“发布图文”。"""
    def click_menu_text(target_texts):
        expression = """
        (() => {
          const targets = __TARGETS__;
          const otherMenuWords = ['发布视频', '发布动态', '发布文章', '视频', '动态'];
          const visible = el => {
            if (!el) return false;
            const r = el.getBoundingClientRect();
            const s = getComputedStyle(el);
            return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
          };
          const textOf = el => String((el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label') || '') || '').trim().replace(/\\s+/g, ' ');
          const inMenuArea = r => r.left >= 55 && r.left <= 760 && r.top >= 35 && r.top <= Math.min(window.innerHeight - 20, 560);
          const rectOk = r => r && r.width > 1 && r.height > 1 && inMenuArea(r);
          const textRangeRect = (el, target) => {
            const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
            let node;
            while ((node = walker.nextNode())) {
              const raw = String(node.nodeValue || '');
              const idx = raw.indexOf(target);
              if (idx < 0) continue;
              const range = document.createRange();
              range.setStart(node, idx);
              range.setEnd(node, idx + target.length);
              const rects = Array.from(range.getClientRects()).filter(rectOk);
              range.detach();
              if (rects.length) return rects[0];
            }
            return null;
          };
          const pushHit = (hits, el, target, source, rect, baseScore) => {
            if (!visible(el)) return null;
            const r = el.getBoundingClientRect();
            if (!inMenuArea(r)) return null;
            const t = textOf(el);
            if (!t || t.length > 60) return null;
            let score = baseScore;
            if (t === target) score += 80;
            if (t.indexOf(target) !== -1) score += 35;
            if (/发布图文/.test(t)) score += 60;
            if (otherMenuWords.some(word => word !== target && t.includes(word))) score -= 55;
            if (r.width > 220 && otherMenuWords.some(word => t.includes(word))) score -= 45;
            if (r.left < 360) score += 25;
            if (r.top > 40 && r.top < window.innerHeight - 40) score += 20;
            if (el.tagName === 'BUTTON' || el.tagName === 'A' || el.getAttribute('role') === 'button') score += 20;
            const clickRect = rect || r;
            const x = clickRect.left + clickRect.width / 2;
            const y = clickRect.top + clickRect.height / 2;
            const at = document.elementFromPoint(x, y);
            hits.push({
              el,
              text: t,
              target,
              source,
              score,
              x,
              y,
              top: Math.round(clickRect.top),
              left: Math.round(clickRect.left),
              w: Math.round(clickRect.width),
              h: Math.round(clickRect.height),
              element_text: at ? textOf(at).slice(0, 40) : ''
            });
          };
          const nodes = Array.from(document.querySelectorAll('button,a,span,div,li,p,[role="button"],[role="menuitem"]'));
          const hits = [];
	          for (const el of nodes) {
	            if (!visible(el)) continue;
	            const t = textOf(el);
	            if (!t) continue;
	            for (const target of targets) {
	              if (target === '图文' && t !== target) continue;
	              if (t === target) {
	                pushHit(hits, el, target, 'exact-element', el.getBoundingClientRect(), 260);
	              } else if (t.includes(target)) {
                const tr = textRangeRect(el, target);
                if (tr) pushHit(hits, el, target, 'text-range', tr, 320);
                else if (t.length <= 24 && !otherMenuWords.some(word => word !== target && t.includes(word))) {
                  pushHit(hits, el, target, 'short-container', el.getBoundingClientRect(), 145);
                }
              }
            }
          }
          for (const el of nodes) {
            if (!visible(el)) continue;
            const r = el.getBoundingClientRect();
            const t = textOf(el);
            if (!/发布图文/.test(t) || !/发布视频|发布动态|视频|动态/.test(t) || !inMenuArea(r)) continue;
            const horizontal = r.width >= r.height * 1.6;
            hits.push({
              el,
              text: t,
              target: '发布图文',
              source: horizontal ? 'container-left-third' : 'container-top-first',
              score: 120,
              x: horizontal ? r.left + Math.min(Math.max(r.width * 0.17, 58), 120) : r.left + Math.min(Math.max(r.width * 0.5, 58), 140),
              y: horizontal ? r.top + r.height / 2 : r.top + Math.min(Math.max(r.height * 0.18, 24), 48),
              top: Math.round(r.top),
              left: Math.round(r.left),
              w: Math.round(r.width),
              h: Math.round(r.height),
              element_text: ''
            });
          }
          const seen = new Set();
          const deduped = hits
            .filter(hit => {
              const key = `${Math.round(hit.x / 4) * 4},${Math.round(hit.y / 4) * 4}`;
              if (seen.has(key)) return false;
              seen.add(key);
              return true;
            })
            .sort((a,b) => b.score - a.score || a.left - b.left || a.top - b.top);
          const hit = deduped[0];
          if (!hit) return null;
          return {
            text: hit.text,
            target: hit.target,
            source: hit.source,
            score: hit.score,
            x: hit.x,
            y: hit.y,
            top: hit.top,
            left: hit.left,
            w: hit.w,
            h: hit.h,
            element_text: hit.element_text,
            candidates: deduped.slice(0, 5).map(item => ({
              text: item.text.slice(0, 40),
              source: item.source,
              score: item.score,
              x: Math.round(item.x),
              y: Math.round(item.y),
              top: item.top,
              left: item.left,
              w: item.w,
              h: item.h
            }))
          };
        })()
        """.replace("__TARGETS__", json.dumps(target_texts, ensure_ascii=False))
        result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": True,
        }, timeout=10)
        value = result.get("result", {}).get("result", {}).get("value")
        if not value:
            raise RuntimeError("未找到菜单项: " + " / ".join(target_texts))
        waited = wait_for_post_rate_limit()
        # 悬停菜单对鼠标路径很敏感：普通 human_chrome_click 会从随机远点移动，容易让弹层消失。
        # 这里使用短距离移动后点击，仍保留 1 QPS 限流和轻微抖动。
        x = float(value["x"]) + random.uniform(-1.5, 1.5)
        y = float(value["y"]) + random.uniform(-1.2, 1.2)
        steps = random.randint(3, 6)
        for i in range(steps):
            send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
                "type": "mouseMoved",
                "x": x + random.uniform(-0.8, 0.8),
                "y": y + random.uniform(-0.8, 0.8),
                "button": "none",
            }, timeout=10)
            time.sleep(random.uniform(0.035, 0.08))
        time.sleep(random.uniform(0.12, 0.22))
        send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
            "type": "mousePressed",
            "x": x,
            "y": y,
            "button": "left",
            "buttons": 1,
            "clickCount": 1,
        }, timeout=10)
        time.sleep(random.uniform(0.07, 0.14))
        send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
            "type": "mouseReleased",
            "x": x,
            "y": y,
            "button": "left",
            "buttons": 0,
            "clickCount": 1,
        }, timeout=10)
        click_result = {"x": x, "y": y, "steps": steps, "waited_seconds": waited, "qps_limit": POST_QPS_LIMIT}
        value.update(click_result)
        return value

    deadline = time.time() + timeout
    last_err = None
    while time.time() < deadline:
        for targets in (["发布图文"], ["图文"]):
            try:
                result = click_menu_text(targets)
                result["entry"] = "left_plus_then_publish_graphic"
                return result
            except RuntimeError as exc:
                last_err = exc
        time.sleep(0.35)
    raise RuntimeError(str(last_err or "未找到图文菜单"))


def click_baijiahao_left_plus_then_graphic(page, risk_level="balanced"):
    """
    逐个悬停左侧栏 + 号候选，直到弹出菜单并点击“发布图文”。
    """
    candidates = _baijiahao_left_plus_candidates(page)
    if not candidates:
        raise RuntimeError("未找到百家号左侧 + 候选坐标")
    tried = []
    for idx, item in enumerate(candidates[:24]):
        x = item.get("x")
        y = item.get("y")
        if x is None or y is None:
            continue
        tried.append({k: item.get(k) for k in ("text", "score", "x", "y", "top", "left", "w", "h", "tag", "cls")})
        try:
            if idx < 8:
                human_chrome_hover(page, x, y, risk_level)
            else:
                for _ in range(3):
                    send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
                        "type": "mouseMoved",
                        "x": x + random.uniform(-2, 2),
                        "y": y + random.uniform(-2, 2),
                        "button": "none",
                    }, timeout=10)
                    time.sleep(0.06)
            time.sleep(0.9)
            try:
                result = _click_baijiahao_graphic_after_plus(page, risk_level=risk_level, timeout=2.2)
                result["plus_candidate"] = item
                result["tried_candidates"] = tried[:12]
                result["trigger"] = "hover"
                return result
            except RuntimeError as hover_exc:
                # Some Baijiahao sidebars open the publish menu on click rather than hover.
                click_trigger = human_chrome_click_from(page, x, y, x, y, risk_level)
                time.sleep(0.65)
                result = _click_baijiahao_graphic_after_plus(page, risk_level=risk_level, timeout=2.8)
                result["plus_candidate"] = item
                result["tried_candidates"] = tried[:12]
                result["trigger"] = "click_after_hover"
                result["hover_error"] = str(hover_exc)
                result["plus_click"] = click_trigger
                return result
        except RuntimeError:
            continue
    raise RuntimeError("已悬停左侧 + 候选但未弹出/点到“发布图文”；候选: " + json.dumps(tried[:12], ensure_ascii=False))


def _probe_baijiahao_page(page, timeout=8):
    """
    探测某个百家号标签页的当前状态：是否已加载、是否已在编辑器、是否可见"图文"入口。

    参数:
        page: Chrome DevTools 页面元信息字典。
        timeout: 单次探测的 WebSocket 等待秒数。页面导航后原句柄会失效，
            用默认 30 秒会让每轮探测都白等一个超时（实测 14 轮耗掉 5 分钟）；
            句柄有效时 Runtime.evaluate 是毫秒级返回，所以这里收紧。

    返回值:
        dict，包含 ready、hasEditor、hasGraphic、url 字段；探测失败返回空字典。

    异常:
        无；任何异常会被吞掉并返回空字典，便于上层迭代多个标签页。
    """
    try:
        result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": """
            (() => ({
              ready: document.readyState,
              hasEditor: !!document.querySelector(
                '[class*="titleInput"] [contenteditable="true"], '
                + '[class*="titleInput"] textarea, '
                + 'textarea[placeholder*="标题"], '
                + 'div[contenteditable="true"][data-placeholder*="标题"]'
              ),
              hasGraphic: (() => {
                const nodes = Array.from(document.querySelectorAll('button,a,div,span,li,p'));
                return nodes.some(node => {
                  const t = (node.innerText || node.textContent || '').trim();
                  return t === '图文' || t === '发图文' || t === '写图文';
                });
              })(),
              url: location.href,
            }))()
            """,
            "returnByValue": True,
        }, timeout=timeout)
        return result.get("result", {}).get("result", {}).get("value") or {}
    except Exception:
        return {}


def _list_baijiahao_pages():
    """获取所有百家号标签页，按"编辑页优先"排序。"""
    pages = [p for p in get_chrome_pages() if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
    pages = [p for p in pages if "baijiahao.baidu.com" in p.get("url", "")]

    def sort_key(p):
        url = p.get("url", "")
        # 编辑页优先；其次是工作台/创作页；最后是首页
        if "/builder/rc/edit" in url:
            return 0
        if "/builder/rc" in url or "/builder" in url:
            return 1
        return 2

    pages.sort(key=sort_key)
    return pages


# 图文编辑器直达地址：+ 号悬停入口经常要 4~6 分钟且大概率失败，先用它兜底
BAIJIHAO_GRAPHIC_EDITOR_URL = "https://baijiahao.baidu.com/builder/rc/edit?type=news"


def click_baijiahao_graphic_tab(force_new=False):
    """
    保证百家号处于图文编辑器状态。逻辑：
      1. 扫描所有百家号标签页，若已存在图文编辑器，直接复用（skip）；
      2. 否则先直达图文编辑器地址，进不去再按左侧 + 号 -> 图文菜单进入。

    参数:
        force_new: 保留参数（兼容旧调用）。+ 号悬停入口成功率低且耗时长，
            而后续填稿会先清空标题与正文，因此即使要求新建也优先复用已有编辑页，
            仅在根本没有编辑器时才走 + 号入口。

    返回值:
        dict，已在编辑器返回 {"ok": True, "skipped": True}；否则返回点击结果。

    异常:
        RuntimeError: 所有标签页都既不在编辑器也找不到"图文"入口时抛出。
    """
    deadline = time.time() + 25
    last_states = []
    direct_nav_tried = False
    while time.time() < deadline:
        pages = _list_baijiahao_pages()
        if not pages:
            time.sleep(0.5)
            continue

        last_states = []
        editor_page = None
        workbench_page = None
        plus_page = None

        for p in pages:
            url = p.get("url", "")
            # 仅当已经在「图文」编辑器（type=picture 或无 type）时才视为可跳过；
            # 不能把 type=article（文章编辑器）当作图文编辑器。
            # 无论 force_new 与否都先记录编辑页：force_new 仅表示优先新建，
            # 保留它作为 + 号入口失败时的安全回退，避免整条发布链路中断。
            if "/builder/rc/edit" in url and "type=article" not in url:
                editor_page = editor_page or p
                last_states.append({"url": url, "via": "url-edit-graphic"})
                continue
            state = _probe_baijiahao_page(p)
            state["url"] = state.get("url") or url
            last_states.append(state)
            if state.get("ready") == "complete" and ("/builder/rc/home" in url or "/builder/rc" in url or "/builder" in url) and "/builder/rc/edit" not in url:
                plus_page = plus_page or p
                continue
            if state.get("ready") == "complete" and state.get("hasGraphic"):
                workbench_page = workbench_page or p
                continue
            # 仅在没有「图文」入口时，把"已在编辑器"作为兜底跳过条件
            if not force_new and state.get("hasEditor") and "type=article" not in url:
                editor_page = editor_page or p

        if editor_page:
            # 已有图文编辑器就直接复用：填稿前会清空标题与正文，不会残留上一篇内容；
            # + 号悬停入口成功率低、失败时要卡好几分钟，能复用就不新建。
            # 必须早于 force_new 的「导航回工作台」分支，否则会把已开的编辑器导走。
            return {"ok": True, "skipped": True, "reason": "已在图文编辑页",
                    "url": editor_page.get("url"), "force_new": bool(force_new)}

        if force_new and pages and not (plus_page or workbench_page):
            # 如果当前命中的是旧编辑页，先导航回工作台，再从左侧 + 新建。
            target = pages[0]
            try:
                navigate_chrome_page(target, PLATFORM_PUBLISH_URLS["baijiahao"])
                app_log("info", "baijiahao.force_new_navigate_home", from_url=target.get("url"))
                time.sleep(2.0)
                continue
            except RuntimeError as exc:
                app_log("warn", "baijiahao.force_new_navigate_failed", error=str(exc))

        creation_page = plus_page or workbench_page
        if creation_page and not direct_nav_tried:
            # 直达编辑器地址优先：+ 号悬停要逐个候选试，失败时能耗掉好几分钟，
            # 用户体感就是「页面呆住了」。直达不成再回落到拟人点击路径。
            direct_nav_tried = True
            state = {}
            try:
                app_log("info", "baijiahao.direct_editor_navigate", url=creation_page.get("url"))
                navigate_chrome_page(creation_page, BAIJIHAO_GRAPHIC_EDITOR_URL)
                time.sleep(3.0)
                # 导航会让原句柄的 webSocketDebuggerUrl 失效，探测就只会返回空字典。
                # 拿着死句柄一轮轮试，每轮都要白等一个超时（实测 14 轮耗掉 5 分钟，
                # 用户体感就是「进了页面又呆住了」），所以探测一空就重拉页面列表换句柄；
                # _list_baijiahao_pages 是编辑页优先排序，换到的正好是导航后那个标签。
                probe_page = creation_page
                stale = 0
                for _ in range(14):
                    state = _probe_baijiahao_page(probe_page)
                    if state.get("ready") == "complete" and state.get("hasEditor"):
                        app_log("info", "baijiahao.direct_editor_ok", url=state.get("url"))
                        return {"ok": True, "skipped": True, "reason": "直接进入图文编辑页",
                                "url": state.get("url"), "via": "direct_navigate"}
                    if state:
                        stale = 0
                    else:
                        stale += 1
                        refreshed = _list_baijiahao_pages()
                        if refreshed:
                            probe_page = refreshed[0]
                        if stale >= 6:
                            # 连续拿不到状态说明 Chrome 侧异常，别再耗着，交回外层重扫页面
                            app_log("warn", "baijiahao.direct_editor_probe_stale", stale=stale)
                            break
                    time.sleep(1.0)
                app_log("warn", "baijiahao.direct_editor_failed", last_state=json.dumps(state, ensure_ascii=False)[:300])
            except RuntimeError as exc:
                app_log("warn", "baijiahao.direct_editor_error", error=str(exc))
            # 直达耗掉的十几秒不能挤占 + 号入口的窗口，否则会直接报「页面加载超时」
            deadline = max(deadline, time.time() + 25)
            # 直达后页面已经变成编辑器地址，重新扫一轮再决定要不要走 + 号
            pages = _list_baijiahao_pages()
            continue
        if creation_page:
            last_err = None
            try:
                app_log("info", "baijiahao.left_plus_entry", url=creation_page.get("url"))
                result = click_baijiahao_left_plus_then_graphic(creation_page, risk_level="balanced")
                return result
            except RuntimeError as exc:
                last_err = exc
            app_log("warn", "baijiahao.left_plus_entry_failed", error=str(last_err))
            if editor_page:
                # + 号入口失败时回退复用已打开的图文编辑器；
                # 后续填稿前会清空标题与正文，复用旧页不会残留上一篇内容。
                app_log("info", "baijiahao.fallback_to_existing_editor", url=editor_page.get("url"), plus_error=str(last_err))
                return {"ok": True, "skipped": True, "reason": "+号入口失败，复用已打开的图文编辑页",
                        "url": editor_page.get("url"), "plus_error": str(last_err)}
            raise RuntimeError("按左侧 + 号进入图文失败: " + str(last_err))
        if editor_page:
            return {"ok": True, "skipped": True, "reason": "已在图文编辑页", "url": editor_page.get("url")}

        time.sleep(0.5)

    raise RuntimeError(
        "百家号页面加载超时，未找到编辑器或\"图文\"入口；最近状态: "
        + json.dumps(last_states, ensure_ascii=False)[:500]
    )


def click_baijiahao_publish_button():
    """
    在百家号编辑页按 1 QPS 限流后模拟点击最终发布按钮。

    参数:
        无。

    返回值:
        dict，包含点击按钮文本、坐标、页面标题和 URL。

    异常:
        RuntimeError: Chrome 调试端口不可用或找不到可点击发布按钮时抛出。
    """
    waited = wait_for_post_rate_limit()
    result = click_text_in_chrome_page("发布", "baijiahao.baidu.com")
    result["waited_seconds"] = waited
    result["qps_limit"] = POST_QPS_LIMIT
    return result


def open_publish_page(platform):
    """
    打开指定平台的发帖页面，并在打开前应用发帖 1 QPS 限流。

    参数:
        platform: 平台标识，如 baijiahao。

    返回值:
        dict，包含浏览器、发布页地址、限流等待秒数等信息。

    异常:
        ValueError: 平台未配置发布入口时抛出。
        RuntimeError: 无法启动 Google Chrome 时由 open_in_chrome 抛出。
    """
    publish_url = PLATFORM_PUBLISH_URLS.get(platform)
    if not publish_url:
        raise ValueError("暂未配置该平台发布入口")
    waited = wait_for_post_rate_limit()
    # reuse_host=True：一篇稿会被反复重试/换封面来源，每次都新开标签会让同站点标签越堆越多，
    # 已有该平台标签页时直接导航复用它（见 _open_tab_fast）。
    result = open_in_chrome(publish_url, reuse_host=True)
    wait_for_chrome_debug_port(timeout=15)
    result["waited_seconds"] = waited
    result["qps_limit"] = POST_QPS_LIMIT
    return result


def read_text_file(path):
    """
    读取 UTF-8 文本文件内容。

    参数:
        path: 文本文件绝对路径。

    返回值:
        str，文件内容。

    异常:
        OSError: 文件不存在或读取失败时抛出。
    """
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def parse_article_text(raw_text):
    """
    从测试稿文本中解析标题和正文。

    参数:
        raw_text: 包含标题和正文标记的原始文本。

    返回值:
        dict，包含 title、content、raw 字段。

    异常:
        ValueError: 标题或正文为空时抛出。
    """
    title_match = re.search(r"\*\*标题：\*\*\s*\n\s*(.+?)\s*(?:\n|$)", raw_text)
    body_match = re.search(r"\*\*正文：\*\*\s*\n([\s\S]*)", raw_text)
    title = title_match.group(1).strip() if title_match else ""
    content = body_match.group(1).strip() if body_match else raw_text.strip()
    if not title:
        raise ValueError("测试稿缺少标题")
    if not content:
        raise ValueError("测试稿缺少正文")
    return {"title": title, "content": content, "raw": raw_text}


def audit_article_before_publish(article, rule_text):
    """
    按封控规则、字数和排版要求执行发布前校验。

    参数:
        article: dict，包含 title 和 content。
        rule_text: 风控规则文本，后续可替换为模型 API 输入上下文。

    返回值:
        dict，包含 passed、errors、warnings、metrics 字段。

    异常:
        无。
    """
    title = article.get("title", "")
    content = article.get("content", "")
    full_text = title + "\n" + content
    errors = []
    warnings = []

    forbidden_keywords = [
        "领导人", "国家秘密", "军事禁区", "赌博", "毒品", "枪支", "管制刀具",
        "传销", "代孕", "器官买卖", "微信号", "QQ号", "二维码", "带单", "喊单",
    ]
    risky_patterns = [
        (r"不转不是中国人|不转.*倒霉|评论区见|求点赞|求关注|点赞关注", "疑似诱导互动或导流表达"),
        (r"震惊|紧急通知|马上删|出大事了", "疑似夸张标题党表达"),
        (r"根治|治百病|稳赚|预测大盘|虚拟币|比特币", "疑似医疗/财经高风险表达"),
        (r"地域黑|网暴|PUA", "疑似引战或不文明表达"),
    ]

    for keyword in forbidden_keywords:
        if keyword in full_text:
            errors.append("命中禁止/高风险关键词: " + keyword)
    for pattern, message in risky_patterns:
        if re.search(pattern, full_text, re.IGNORECASE):
            errors.append(message)

    title_len = len(title)
    content_len = len(re.sub(r"\s+", "", content))
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", content) if p.strip()]
    long_paragraphs = [idx + 1 for idx, p in enumerate(paragraphs) if len(p) > 500]

    if title_len < 6:
        errors.append("标题过短，建议至少 6 个字")
    if title_len > 64:
        errors.append("标题过长，百家号标题最多 64 个字")
    if content_len < 100:
        errors.append("正文过短，建议至少 100 个字")
    if content_len > 5000:
        errors.append("正文过长，建议不超过 5000 个字")
    if len(paragraphs) < 3:
        warnings.append("段落较少，建议拆分为 3 段以上")
    if long_paragraphs:
        warnings.append("存在过长段落: " + ",".join(map(str, long_paragraphs)))
    if "### 一、 绝对红线" not in rule_text:
        warnings.append("规则文件格式可能不完整")

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "metrics": {
            "title_length": title_len,
            "content_length": content_len,
            "paragraph_count": len(paragraphs),
        },
    }


def get_target_chrome_page(url_keyword):
    """
    获取匹配 URL 关键字的 Chrome 页面。

    参数:
        url_keyword: 页面 URL 关键字。

    返回值:
        dict，Chrome DevTools 页面元信息。

    异常:
        RuntimeError: 未找到可控制页面时抛出。
    """
    pages = [p for p in get_chrome_pages() if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
    matched = [p for p in pages if url_keyword in p.get("url", "")]
    pages = matched or pages
    if not pages:
        raise RuntimeError("没有可控制的 Chrome 页面")
    if "baijiahao.baidu.com" in url_keyword:
        def sort_key(p):
            url = p.get("url", "")
            if "/builder/rc/edit" in url:
                return 0
            if "/builder/rc/home" in url:
                return 2
            if "/builder/rc" in url or "/builder" in url:
                return 1
            return 3
        pages.sort(key=sort_key)
    return pages[0]


def wait_for_target_chrome_page(url_keyword, timeout=10, fallback_any=False):
    """
    等待 Chrome 调试端口重新暴露指定页面。

    百家号从工作台跳进编辑器时，/json 列表有时会短暂不带 webSocketDebuggerUrl。
    这里做轻量重试，避免刚进编辑页后误判为“没有可控制的 Chrome 页面”。
    """
    deadline = time.time() + timeout
    last_error = None
    last_seen = []
    while True:
        try:
            pages = [p for p in get_chrome_pages() if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
            last_seen = [
                {
                    "url": p.get("url", ""),
                    "title": p.get("title", ""),
                    "has_ws": bool(p.get("webSocketDebuggerUrl")),
                }
                for p in pages[:8]
            ]
            matched = [p for p in pages if url_keyword in p.get("url", "")]
            candidates = matched or (pages if fallback_any else [])
            if candidates:
                if "baijiahao.baidu.com" in url_keyword:
                    def sort_key(p):
                        url = p.get("url", "")
                        if "/builder/rc/edit" in url:
                            return 0
                        if "/builder/rc" in url or "/builder" in url:
                            return 1
                        if "/builder/rc/home" in url:
                            return 2
                        return 3
                    candidates.sort(key=sort_key)
                return candidates[0]
        except RuntimeError as exc:
            last_error = exc
        if time.time() >= deadline:
            break
        time.sleep(0.5)
    if last_error and not last_seen:
        raise RuntimeError(str(last_error))
    raise RuntimeError("没有可控制的 Chrome 页面，最近页面: " + json.dumps(last_seen, ensure_ascii=False)[:500])


def resolve_baijiahao_editor_page(page=None, timeout=10):
    """
    优先复用已等待到的编辑页句柄；没有句柄时再从 Chrome /json 列表刷新。
    """
    if page and page.get("webSocketDebuggerUrl"):
        return page
    return wait_for_target_chrome_page("baijiahao.baidu.com", timeout=timeout)


def run_on_baijiahao_editor_page(page, expression, timeout=30, await_promise=False, retry_timeout=10):
    """
    在百家号编辑页执行 JS；如果原页面句柄失效，刷新目标页后重试一次。
    """
    page = resolve_baijiahao_editor_page(page, timeout=retry_timeout)
    params = {
        "expression": expression,
        "returnByValue": True,
    }
    if await_promise:
        params["awaitPromise"] = True
    try:
        return send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", params, timeout=timeout)
    except RuntimeError as exc:
        refreshed = wait_for_target_chrome_page("baijiahao.baidu.com", timeout=retry_timeout)
        app_log(
            "warn",
            "baijiahao.refresh_editor_page_after_cdp_fail",
            old_url=page.get("url"),
            new_url=refreshed.get("url"),
            error=str(exc),
        )
        return send_chrome_command(refreshed["webSocketDebuggerUrl"], "Runtime.evaluate", params, timeout=timeout)


def wait_for_baijiahao_editor(timeout=45):
    """
    等待百家号从首页/工作台跳转到图文编辑页，并确认标题输入区已出现。

    参数:
        timeout: 等待秒数。

    返回值:
        dict，匹配到的 Chrome 页面。

    异常:
        RuntimeError: 超时仍未进入编辑器时抛出。
    """
    deadline = time.time() + timeout
    last_states = []
    while time.time() < deadline:
        pages = _list_baijiahao_pages()
        last_states = []
        for p in pages:
            state = _probe_baijiahao_page(p)
            url = state.get("url") or p.get("url", "")
            state["url"] = url
            last_states.append(state)
            if "/builder/rc/edit" in url or state.get("hasEditor"):
                # 再缓一拍，等 React/iframe 编辑器水合完成
                time.sleep(2.0)
                return p
        time.sleep(1.0)
    raise RuntimeError("等待百家号图文编辑器超时: " + json.dumps(last_states, ensure_ascii=False)[:500])


def close_extra_baijiahao_pages(keep_page=None, close_editor_pages=False):
    """
    关闭多余的百家号首页/工作台页，避免后续 CDP 操作命中错误标签页。

    参数:
        keep_page: 需要保留的编辑页元信息，可为空。
        close_editor_pages: 是否连其它编辑页一起关掉。自动发布流程必须传 True——
            后面的封面、发布按钮等步骤是各自去 Chrome 里找编辑页的，
            残留的旧编辑页会让它们操作到上一篇稿子上（实测封面步骤就选错了页）。

    返回值:
        list[str]，被关闭页面 URL。

    异常:
        无；关闭失败只记录日志，不影响主流程。
    """
    closed = []
    keep_id = keep_page.get("id") if keep_page else None
    try:
        for p in get_chrome_pages():
            url = p.get("url", "")
            if p.get("type") != "page" or "baijiahao.baidu.com" not in url:
                continue
            if keep_id and p.get("id") == keep_id:
                continue
            # 默认只关首页/工作台/空白页；不关其它编辑页，避免误删用户正在看的内容。
            if "/builder/rc/edit" in url and not close_editor_pages:
                continue
            if "/builder/rc/edit" in url or "/builder/rc/home" in url or "/builder/rc" in url or url.rstrip("/") == "https://baijiahao.baidu.com":
                try:
                    close_url = "http://127.0.0.1:%d/json/close/%s" % (CHROME_REMOTE_DEBUGGING_PORT, p.get("id"))
                    _chrome_http_open(close_url, timeout=3).read()
                    closed.append(url)
                except Exception as exc:
                    app_log("warn", "baijiahao.close_extra_failed", url=url, error=str(exc))
        if closed:
            app_log("info", "baijiahao.close_extra_pages", closed=closed)
    except Exception as exc:
        app_log("warn", "baijiahao.close_extra_exception", error=str(exc))
    return closed


def reset_baijiahao_editor_scroll(page=None):
    """
    将百家号编辑页的 window 与内部滚动容器全部复位到顶部，避免沿用上次草稿停留在底部的滚动状态。

    参数:
        无。

    返回值:
        dict，包含被复位的滚动容器数量。

    异常:
        RuntimeError: CDP 执行失败时抛出。
    """
    expression = """
    (() => {
      window.scrollTo(0, 0);
      document.documentElement.scrollTop = 0;
      document.body.scrollTop = 0;
      const scrollers = Array.from(document.querySelectorAll('main,section,article,div')).filter(el => {
        const s = getComputedStyle(el);
        return (/(auto|scroll)/.test(s.overflowY) || el.scrollHeight > el.clientHeight + 80) && el.scrollTop > 0;
      });
      scrollers.forEach(el => { el.scrollTop = 0; });
      return {ok:true, scrollerCount: scrollers.length, url: location.href};
    })()
    """
    result = run_on_baijiahao_editor_page(page, expression, timeout=30, retry_timeout=12)
    return result.get("result", {}).get("result", {}).get("value") or {"ok": False}


def wait_for_baijiahao_content_editor(page=None, timeout=45):
    """
    等正文编辑器（懒加载 iframe）真正挂载好再写内容。

    参数:
        page: 编辑页元信息，可为空。
        timeout: 等待秒数。

    返回值:
        dict，可用的编辑页元信息。

    异常:
        RuntimeError: 超时仍找不到可编辑正文区时抛出。

    说明:
        以前只等 URL 变成 /builder/rc/edit 就直接写，标题（React 早挂载）能写进去、
        正文 iframe 还没出来，于是报 iframeFound:false、正文空白。
    """
    expression = """
    (() => {
      const frames = Array.from(document.querySelectorAll('iframe'));
      for (const frame of frames) {
        let doc = null;
        try { doc = frame.contentDocument || (frame.contentWindow && frame.contentWindow.document); } catch (e) { continue; }
        if (!doc || !doc.body) continue;
        const rect = frame.getBoundingClientRect();
        if (rect.width < 200 || rect.height < 100) continue;
        if (doc.body.isContentEditable || doc.querySelector('[contenteditable="true"]')) {
          return {ready: true, iframeId: frame.id || '', bodyCls: String(doc.body.className || '')};
        }
      }
      return {ready: false, iframeCount: frames.length, url: location.href};
    })()
    """
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        page = resolve_baijiahao_editor_page(page, timeout=12)
        result = run_on_baijiahao_editor_page(page, expression, timeout=20, retry_timeout=12)
        last = result.get("result", {}).get("result", {}).get("value") or {}
        if last.get("ready"):
            return page
        time.sleep(1.5)
    raise RuntimeError("等待百家号正文编辑器超时: " + json.dumps(last, ensure_ascii=False)[:300])


_BJH_TITLE_READ_EXPR = """
(() => {
  const container = document.querySelector(
    '[class*="client_components_titleInput"], [class*="client_pages_edit_components_titleInput"]');
  const editor = container && container.querySelector('[contenteditable="true"]');
  const simulator = container && container.querySelector('textarea');
  const text = editor ? String(editor.innerText || editor.textContent || '')
                      : (simulator ? String(simulator.value || '') : '');
  // 页面自己的「N/64」计数器来自 React 状态，是标题真没真进内部状态的交叉验证；
  // 它不在 titleInput 容器里，得往上逐层找
  const counter = (() => {
    let node = container;
    for (let i = 0; i < 4 && node; i++) {
      const m = String(node.innerText || '').match(/(\\d+)\\s*\\/\\s*64/);
      if (m) return Number(m[1]);
      node = node.parentElement;
    }
    return null;
  })();
  return {found: !!(editor || simulator), viaEditor: !!editor, text: text,
          length: text.length, counter: counter};
})()
"""

_BJH_TITLE_BOX_EXPR = """
(() => {
  const container = document.querySelector(
    '[class*="client_components_titleInput"], [class*="client_pages_edit_components_titleInput"]');
  const editor = container && container.querySelector('[contenteditable="true"]');
  const simulator = container && container.querySelector('textarea');
  const target = editor || simulator;
  if (!target) return {found: false, reason: 'title_box_not_found'};
  // 正文真实输入会把页面滚到正文区，标题框滚出视口后就算不出可点击坐标了，
  // 所以定位前先回到顶部（含内部滚动容器）
  const backToTop = () => {
    try {
      window.scrollTo(0, 0);
      document.documentElement.scrollTop = 0;
      document.body.scrollTop = 0;
      Array.from(document.querySelectorAll('main,section,div')).forEach(el => {
        try { if (el.scrollTop > 0 && el.scrollHeight > el.clientHeight + 80) el.scrollTop = 0; } catch (e) {}
      });
    } catch (e) {}
  };
  // 顶部固定工具条可能盖住标题框上沿，逐个候选点做命中测试，只点真正能点到的位置
  const pick = () => {
    const rect = target.getBoundingClientRect();
    if (rect.width < 40 || rect.height < 8) {
      return {reason: 'title_box_invisible', blockedBy: null,
              rect: {top: Math.round(rect.top), left: Math.round(rect.left),
                     width: Math.round(rect.width), height: Math.round(rect.height)}};
    }
    let lastTopEl = null;
    for (const dy of [0.5, 0.3, 0.7, 0.15]) {
      for (const dx of [0.25, 0.5, 0.08]) {
        const x = Math.round(rect.left + rect.width * dx);
        const y = Math.round(rect.top + rect.height * dy);
        if (x < 4 || y < 4 || x > window.innerWidth - 4 || y > window.innerHeight - 4) continue;
        const topEl = document.elementFromPoint(x, y);
        if (!topEl) continue;
        lastTopEl = topEl;
        if (target.contains(topEl) || topEl.contains(target) || (container && container.contains(topEl))) {
          return {x: x, y: y};
        }
      }
    }
    return {reason: 'title_box_not_clickable',
            blockedBy: lastTopEl ? (lastTopEl.tagName + '.' + String(lastTopEl.className || '').slice(0, 60)) : null,
            rect: {top: Math.round(rect.top), left: Math.round(rect.left),
                   width: Math.round(rect.width), height: Math.round(rect.height)}};
  };
  backToTop();
  let point = pick();
  if (!point.x) {
    // 回顶没解决就把标题框自己滚到视口中间再试一次
    try { target.scrollIntoView({block: 'center'}); } catch (e) {}
    const retry = pick();
    if (retry.x) point = retry;
    else point = Object.assign(point, {retry: retry});
  }
  if (!point.x) {
    return Object.assign({found: false, viaEditor: !!editor}, point);
  }
  return {found: true, x: point.x, y: point.y, viaEditor: !!editor};
})()
"""


def read_baijiahao_editor_title(page):
    """
    只读百家号标题框当前内容与页面计数器，不改任何编辑器状态。

    参数:
        page: 百家号编辑页句柄。

    返回值:
        dict，含 found、text、length、counter；读取失败返回空字典。
    """
    return _bjh_eval_value(page, _BJH_TITLE_READ_EXPR, timeout=20) or {}


def write_baijiahao_editor_title(page, title, attempts=3):
    """
    用 CDP 真实鼠标点击 + 真实键盘把标题写进百家号标题框。

    标题框是 Lexical 富文本，JS 写不进去：select-all + execCommand('delete') 的删除
    不会落进它的内部状态，随后的 insertText 只会一路追加，实测 40 字标题被写成
    240 字（6 遍），直接顶破 64 字上限；而平台保存的是内部状态，页面上看着正常，
    发出去的作品标题却是重复的。真实键盘的 Ctrl+A / Delete 走浏览器原生编辑命令，
    Lexical 能正确同步，和正文真实输入用的是同一套已验证的按键序列。

    参数:
        page: 百家号编辑页句柄。
        title: str，期望标题。
        attempts: int，最多重试轮次；每轮都先清空再写，写完读回校验。

    返回值:
        dict，含 ok、attempts、写入后读到的标题文本与页面计数器。

    异常:
        RuntimeError: 找不到标题框，或重试后标题仍与期望不一致时抛出。
    """
    page = resolve_baijiahao_editor_page(page, timeout=12)
    ws_url = page["webSocketDebuggerUrl"]
    expect = str(title or "").strip()
    last = {}
    for attempt in range(1, attempts + 1):
        box = _bjh_eval_value(page, _BJH_TITLE_BOX_EXPR, timeout=20) or {}
        if not box.get("found"):
            # 弹窗未关完、页面还在重排时标题框会瞬时不可点，给几轮重试而不是直接失败
            last = box
            app_log("warn", "baijiahao.title_box_unavailable", attempt=attempt,
                    state=json.dumps(box, ensure_ascii=False)[:300])
            time.sleep(1.5)
            continue
        for event_type in ("mouseMoved", "mousePressed", "mouseReleased"):
            params = {"type": event_type, "x": box["x"], "y": box["y"], "button": "left",
                      "clickCount": 0 if event_type == "mouseMoved" else 1}
            if event_type == "mousePressed":
                params["buttons"] = 1
            send_chrome_command(ws_url, "Input.dispatchMouseEvent", params, timeout=10)
            time.sleep(0.1)
        time.sleep(0.35)
        send_chrome_command(ws_url, "Input.dispatchKeyEvent", {
            "type": "keyDown", "key": "a", "code": "KeyA",
            "windowsVirtualKeyCode": 65, "nativeVirtualKeyCode": 65,
            "modifiers": 2, "commands": ["selectAll"],
        }, timeout=10)
        send_chrome_command(ws_url, "Input.dispatchKeyEvent", {
            "type": "keyUp", "key": "a", "code": "KeyA",
            "windowsVirtualKeyCode": 65, "nativeVirtualKeyCode": 65, "modifiers": 2,
        }, timeout=10)
        time.sleep(0.3)
        for key_type in ("rawKeyDown", "keyUp"):
            send_chrome_command(ws_url, "Input.dispatchKeyEvent", {
                "type": key_type, "key": "Delete", "code": "Delete",
                "windowsVirtualKeyCode": 46, "nativeVirtualKeyCode": 46,
            }, timeout=10)
        time.sleep(0.4)
        cleared = read_baijiahao_editor_title(page)
        send_chrome_command(ws_url, "Input.insertText", {"text": expect}, timeout=15)
        time.sleep(1.0)
        last = read_baijiahao_editor_title(page)
        last["attempts"] = attempt
        last["cleared_length"] = cleared.get("length")
        if str(last.get("text") or "").strip() == expect:
            last["ok"] = True
            app_log("info", "baijiahao.title_written", attempt=attempt,
                    length=last.get("length"), counter=last.get("counter"))
            return last
        app_log("warn", "baijiahao.title_write_mismatch", attempt=attempt,
                expect_length=len(expect), state=json.dumps(last, ensure_ascii=False)[:300])
    last["ok"] = False
    raise RuntimeError("标题写入失败，重试 %s 次后仍未写成: %s"
                       % (attempts, json.dumps(last, ensure_ascii=False)[:400]))


def fill_baijiahao_article(article, page=None):
    """
    将标题和正文写入已打开的百家号图文编辑页，不点击最终发布按钮。

    参数:
        article: dict，包含 title 和 content。

    返回值:
        dict，包含写入结果、页面标题和 URL。

    异常:
        RuntimeError: 找不到编辑页或写入失败时抛出。
    """
    expression = """
    (() => {
      try {
        const title = %s;
        const content = %s;
        const escapeHtml = value => value.replace(/[&<>]/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[ch]));
        const setValue = (el, value) => {
          if (!el) return false;
          el.focus();
          if (el.tagName === 'BODY' || el === contentEl) {
            el.innerHTML = value.split('\\n').filter(line => line.trim()).map(line => '<p>' + escapeHtml(line) + '</p>').join('');
          } else if (el.isContentEditable) {
            el.innerText = value;
          } else if ('value' in el && /^(INPUT|TEXTAREA)$/.test(el.tagName)) {
            el.value = value;
          } else {
            el.textContent = value;
          }
          el.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'insertText', data: value}));
          el.dispatchEvent(new Event('change', {bubbles: true}));
          return true;
        };
        window.scrollTo(0, 0);
        document.documentElement.scrollTop = 0;
        document.body.scrollTop = 0;
        Array.from(document.querySelectorAll('main,section,article,div')).forEach(el => {
          try {
            if (el.scrollTop > 0 && el.scrollHeight > el.clientHeight + 80) el.scrollTop = 0;
          } catch (e) {}
        });
        const visible = el => {
          const rect = el.getBoundingClientRect();
          return rect.width > 0 && rect.height > 0;
        };
        const popupClosers = [];
        const closeSelectors = [
          '.cheetah-tour-close', '.cheetah-modal-close', '.cheetah-popconfirm .cheetah-btn',
          '.cheetah-tour-buttons .cheetah-btn', '.cheetah-modal-footer .cheetah-btn-primary',
          '.bjh-modal-close', '.bjh-popconfirm-close', '.cheetah-popover-inner .cheetah-btn',
          '[aria-label="Close"]', '.anticon-close', '.close', 'button.close'
        ];
        const closeKeywords = ['下一步', '我知道了', '知道了', '跳过', '关闭', '稍后再说', '不再提示', '确定', '好的', '继续', '同意', '我已阅读'];
        const fireClick = el => {
          try {
            el.scrollIntoView({block:'center'});
            const rect = el.getBoundingClientRect();
            if (rect.width <= 0 || rect.height <= 0) return false;
            ['mousedown','mouseup','click'].forEach(type => {
              el.dispatchEvent(new MouseEvent(type, {bubbles:true, cancelable:true, view:window, button:0, clientX: rect.left + rect.width/2, clientY: rect.top + rect.height/2}));
            });
            return true;
          } catch (e) { return false; }
        };
        for (let pass = 0; pass < 6; pass++) {
          let acted = false;
          closeSelectors.forEach(sel => {
            document.querySelectorAll(sel).forEach(el => {
              if (visible(el) && fireClick(el)) { popupClosers.push({sel, mode: 'selector'}); acted = true; }
            });
          });
          Array.from(document.querySelectorAll('button, a, span, div')).forEach(el => {
            if (!visible(el)) return;
            const text = (el.innerText || el.textContent || '').trim();
            if (!text || text.length > 12) return;
            if (closeKeywords.indexOf(text) === -1) return;
            if (fireClick(el)) { popupClosers.push({text, mode: 'keyword'}); acted = true; }
          });
          if (!acted) break;
        }
        // 正文编辑器是懒加载的 iframe，id 还会随百家号版本变（edui1/ueditor_0…），
        // 所以先按老 id 找，找不到就遍历所有 iframe 取里面可编辑的正文区。
        const findContentTarget = () => {
          const frames = Array.from(document.querySelectorAll('iframe'));
          const preferred = document.querySelector('#edui1_iframeholder iframe') || document.querySelector('iframe#ueditor_0');
          const ordered = preferred ? [preferred].concat(frames.filter(f => f !== preferred)) : frames;
          for (const frame of ordered) {
            let doc = null;
            try { doc = frame.contentDocument || (frame.contentWindow && frame.contentWindow.document); } catch (e) { continue; }
            if (!doc || !doc.body) continue;
            const rect = frame.getBoundingClientRect();
            if (rect.width < 200 || rect.height < 100) continue;
            if (doc.body.isContentEditable) return {frame, el: doc.body};
            const inner = doc.querySelector('[contenteditable="true"]');
            if (inner) return {frame, el: inner};
          }
          return null;
        };
        const contentTarget = findContentTarget();
        const iframe = contentTarget && contentTarget.frame;
        const contentEl = contentTarget && contentTarget.el;
        const textInputs = Array.from(document.querySelectorAll('input, textarea'));
        const editableNodes = Array.from(document.querySelectorAll('[contenteditable="true"]'));
        const titleRelatedNodes = Array.from(document.querySelectorAll('[class*="title"], [placeholder*="标题"], [aria-label*="标题"]'));
        const titleContainer = document.querySelector('[class*="client_components_titleInput"], [class*="client_pages_edit_components_titleInput"]');
        const titleEditor = titleContainer && titleContainer.querySelector('[contenteditable="true"]');
        const titleSimulator = titleContainer && titleContainer.querySelector('textarea');
        const isTitleNode = el => !!el && (el === titleEditor || el === titleSimulator ||
          (!!titleContainer && titleContainer.contains(el)));
        const clearNode = el => {
          if (!el || !visible(el)) return false;
          if (el === contentEl || el.tagName === 'BODY') return false;
          // 标题框是 Lexical 富文本：直接改 innerText 会让 DOM 与内部状态脱钩，
          // 接着 select-all + delete 选中的是空 DOM，旧标题留在状态里，新标题被追加在后面
          if (isTitleNode(el)) return false;
          if (el.isContentEditable) {
            el.innerText = '';
          } else if ('value' in el) {
            el.value = '';
          } else {
            return false;
          }
          el.dispatchEvent(new Event('input', {bubbles: true}));
          el.dispatchEvent(new Event('change', {bubbles: true}));
          return true;
        };
        const clearCount = textInputs.concat(editableNodes).filter(clearNode).length;
        const mainEditors = Array.from(document.querySelectorAll('[contenteditable="true"], textarea[class*="simulator"]'));
        let mainEditorClearCount = 0;
        mainEditors.forEach(el => {
          if (isTitleNode(el)) return;
          const descriptor = String(el.className || '');
          if (/FeEditorApp|editor|simulator/.test(descriptor)) {
            if (el.isContentEditable) {
              el.innerText = '';
            } else if (/^(INPUT|TEXTAREA)$/.test(el.tagName)) {
              el.value = '';
            }
            el.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'deleteContentBackward', data: null}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
            mainEditorClearCount += 1;
          }
        });
        if (contentEl) {
          contentEl.innerHTML = '';
          contentEl.dispatchEvent(new Event('input', {bubbles: true}));
          contentEl.dispatchEvent(new Event('change', {bubbles: true}));
        }
        const describe = el => {
          if (!el) return null;
          const rect = el.getBoundingClientRect();
          return {
            tag: el.tagName,
            cls: String(el.className || ''),
            id: el.id || '',
            placeholder: el.getAttribute('placeholder') || '',
            aria: el.getAttribute('aria-label') || '',
            text: String(el.innerText || el.textContent || el.value || '').slice(0, 80),
            rect: {left: Math.round(rect.left), top: Math.round(rect.top), width: Math.round(rect.width), height: Math.round(rect.height)},
          };
        };
        const titlePool = Array.from(new Set(textInputs.concat(titleRelatedNodes).concat(editableNodes)));
        let titleEl = null;
        let titleOk = false;
        if (titleEditor) {
          // 标题框是 Lexical 富文本，JS 写不进去：select-all + execCommand('delete') 的删除
          // 不落进内部状态，insertText 只会一路追加（实测 40 字被写成 240 字），
          // 往隐藏 textarea 派发 input、直接改 innerText 也都会让 DOM 与状态脱钩。
          // 这里完全不碰它，改由 write_baijiahao_editor_title 用真实鼠标键盘写入。
          titleEl = titleEditor;
        }
        const isTitleLike = el => {
          if (!visible(el)) return false;
          if (el === contentEl || el.tagName === 'BODY') return false;
          const descriptor = [el.id, el.className, el.getAttribute('placeholder'), el.getAttribute('aria-label'), el.getAttribute('data-placeholder')].map(v => String(v || '')).join(' ');
          const rect = el.getBoundingClientRect();
          if (/popconfirm|popover|tooltip|tour|notification|modal/i.test(descriptor)) return false;
          const ancestorDescriptor = [el.parentElement && el.parentElement.className, el.closest('[class*="titleInput"]') && el.closest('[class*="titleInput"]').className].map(v => String(v || '')).join(' ');
          if (/titleInput/.test(ancestorDescriptor) && el.isContentEditable && rect.top > 100 && rect.top < 260 && rect.height >= 20 && rect.height < 120) return true;
          if (/FeEditorApp|ueditor|editor|simulator/.test(descriptor)) return false;
          if (rect.height > 180) return false;
          if (rect.top < 60 || rect.top > 260) return false;
          if (/标题|^title$|Title/.test(descriptor)) return true;
          return rect.top > 70 && rect.top < 260 && rect.left > 80 && rect.left < 1000 && rect.width > 260 && rect.height >= 20 && rect.height < 120;
        };
        if (!titleEl) {
          titleEl = titlePool.find(isTitleLike);
          titleOk = setValue(titleEl, title);
        }
        const contentOk = setValue(contentEl, content);
        let actualTitleText = '';
        if (titleEditor) {
          // 以标题框自身为准：隐藏 textarea 只是 Lexical 的镜像，滞后且不反映真实状态
          actualTitleText = String(titleEditor.innerText || titleEditor.textContent || '');
        } else if (titleSimulator && titleSimulator.value) {
          actualTitleText = String(titleSimulator.value || '');
        } else if (titleEl) {
          actualTitleText = String((/^(INPUT|TEXTAREA)$/.test(titleEl.tagName) ? titleEl.value : (titleEl.innerText || titleEl.textContent)) || '');
        }
        const actualContentLength = contentEl ? String(contentEl.value || contentEl.innerText || contentEl.textContent || '').trim().length : 0;
        return {
          titleOk,
          titleDeferred: !!titleEditor,
          contentOk,
          actualTitleLength: actualTitleText.length,
          actualTitleText,
          actualContentLength,
          titleSelector: titleEl ? (titleEl.tagName + (titleEl.id ? '#' + titleEl.id : '') + (titleEl.className ? '.' + String(titleEl.className).replace(/\s+/g, '.') : '')) : null,
          contentSelector: contentEl ? ('IFRAME' + (iframe && iframe.id ? '#' + iframe.id : '') + ' ' + contentEl.tagName + (contentEl.className ? '.' + String(contentEl.className).replace(/\s+/g, '.') : '')) : null,
          debug: {
            popupClosers,
            clearCount,
            mainEditorClearCount,
            textInputCount: textInputs.length,
            editableCount: editableNodes.length,
            titleRelatedCount: titleRelatedNodes.length,
            titleCandidates: titlePool.filter(isTitleLike).slice(0, 8).map(describe),
            iframeFound: !!iframe,
            iframeId: iframe ? iframe.id : null,
            contentBodyFound: !!contentEl,
          },
        };
      } catch (error) {
        return {titleOk: false, contentOk: false, error: String(error && error.stack || error)};
      }
    })()
    """ % (json.dumps(article["title"]), json.dumps(article["content"]))
    page = resolve_baijiahao_editor_page(page, timeout=12)
    page = wait_for_baijiahao_content_editor(page, timeout=45)
    result = run_on_baijiahao_editor_page(page, expression, timeout=30, await_promise=True, retry_timeout=12)
    value = result.get("result", {}).get("result", {}).get("value")
    if not value or not value.get("contentOk") or not (value.get("titleOk") or value.get("titleDeferred")):
        raise RuntimeError("未能完整写入标题或正文: " + json.dumps(value, ensure_ascii=False))
    if not value.get("titleDeferred"):
        # 老版页面的标题框是普通 input/textarea，JS 直写就够，这里只做一次内容校验
        if str(value.get("actualTitleText") or "").strip() != str(article["title"]).strip():
            raise RuntimeError("标题写入异常，当前标题内容与测试标题不一致: " + json.dumps(value, ensure_ascii=False))
        if value.get("actualTitleLength", 0) > 64:
            raise RuntimeError("标题写入异常，当前标题框长度超过 64，疑似正文被写入标题框: " + json.dumps(value, ensure_ascii=False))
    typed = type_baijiahao_body(article, page=page)
    value["typed_body"] = typed
    if value.get("titleDeferred"):
        # 标题放到正文之后写：正文真实输入会把焦点移进 iframe，先写标题有被
        # Ctrl+A 顺带清掉的风险；最后写就没有这个隐患。
        value["title_write"] = write_baijiahao_editor_title(page, article["title"])
        # Lexical 会在微任务里把内部状态回写 DOM，隔一拍再只读复核一次
        final_title = read_baijiahao_editor_title(page)
        value["final_title"] = final_title
        if str(final_title.get("text") or "").strip() != str(article["title"]).strip():
            raise RuntimeError("标题写入后又被编辑器改写，拒绝继续发布: " + json.dumps(final_title, ensure_ascii=False)[:300])
        # JS 阶段读到的 actualTitleText 是复用编辑页里的残留内容（与本次写入无关），
        # 用真实写入结果覆盖，对外保留「读到什么就是写了什么」的语义
        value["actualTitleText"] = str(final_title.get("text") or "")
        value["actualTitleLength"] = len(value["actualTitleText"])
    return {"ok": True, "title": page.get("title"), "url": page.get("url"), "fill_result": value}


BAIJIAHAO_WORD_COUNT_EXPR = r"""
(() => {
  const body = String(document.body.innerText || '').replace(/\s+/g, ' ');
  const m = body.match(/字数\s*(\d+)/);
  return m ? Number(m[1]) : null;
})()
"""


def read_baijiahao_word_count(page):
    """
    读取百家号编辑页底部自己显示的「字数 N」。

    说明:
        这是唯一可信的「正文进没进编辑器」判据。直接改 iframe 的 DOM 能让页面看起来有正文，
        但 UEditor 内部状态没变，字数一直是 0，点发布按钮不会有任何反应也不报错。

    返回值:
        int 或 None（页面上找不到字数标签时）。
    """
    result = run_on_baijiahao_editor_page(page, BAIJIAHAO_WORD_COUNT_EXPR, timeout=15)
    return result.get("result", {}).get("result", {}).get("value")


def type_baijiahao_body(article, page=None):
    """
    用真实键盘输入把正文敲进百家号正文编辑器，并以平台自己的「字数」为成功判据。

    参数:
        article: dict，含 content。
        page: 已定位的编辑页句柄，可为空。

    返回值:
        dict，含 word_count、paragraphs 等。

    异常:
        RuntimeError: 找不到正文编辑器，或输入后平台字数仍为 0 时抛出。
    """
    content = str(article.get("content") or "")
    paragraphs = [line.strip() for line in content.split("\n") if line.strip()]
    if not paragraphs:
        raise RuntimeError("文章正文为空，无法写入百家号")
    page = resolve_baijiahao_editor_page(page, timeout=12)
    page = wait_for_baijiahao_content_editor(page, timeout=45)
    ws_url = page["webSocketDebuggerUrl"]

    locate_expr = r"""
    (() => {
      for (const frame of Array.from(document.querySelectorAll('iframe'))) {
        let doc = null;
        try { doc = frame.contentDocument || (frame.contentWindow && frame.contentWindow.document); } catch (e) { continue; }
        if (!doc || !doc.body) continue;
        if (!doc.body.isContentEditable && !doc.querySelector('[contenteditable="true"]')) continue;
        const rect = frame.getBoundingClientRect();
        if (rect.width < 200 || rect.height < 100) continue;
        // 顶部固定工具条会盖住 iframe 上沿，取靠上但不越界的点，并做命中测试
        for (const dy of [120, 200, 60, 280]) {
          const x = Math.round(rect.left + rect.width / 2);
          const y = Math.round(rect.top + Math.min(dy, rect.height - 20));
          if (x < 4 || y < 4 || x > window.innerWidth - 4 || y > window.innerHeight - 4) continue;
          const topEl = document.elementFromPoint(x, y);
          if (topEl === frame || frame.contains(topEl)) return {x, y, iframeId: frame.id || ''};
        }
      }
      return null;
    })()
    """
    located = run_on_baijiahao_editor_page(page, locate_expr, timeout=20) \
        .get("result", {}).get("result", {}).get("value")
    if not located:
        raise RuntimeError("找不到可点击的百家号正文编辑区，无法进行真实输入")

    for etype in ("mouseMoved", "mousePressed", "mouseReleased"):
        send_chrome_command(ws_url, "Input.dispatchMouseEvent", {
            "type": etype, "x": located["x"], "y": located["y"], "button": "left",
            "clickCount": 0 if etype == "mouseMoved" else 1,
        }, timeout=10)
        time.sleep(0.12)
    time.sleep(0.4)

    # 清掉 DOM 直写留下的残留，否则真实输入会追加在后面
    send_chrome_command(ws_url, "Input.dispatchKeyEvent", {
        "type": "keyDown", "key": "a", "code": "KeyA",
        "windowsVirtualKeyCode": 65, "nativeVirtualKeyCode": 65,
        "modifiers": 2, "commands": ["selectAll"],
    }, timeout=10)
    send_chrome_command(ws_url, "Input.dispatchKeyEvent", {
        "type": "keyUp", "key": "a", "code": "KeyA",
        "windowsVirtualKeyCode": 65, "nativeVirtualKeyCode": 65, "modifiers": 2,
    }, timeout=10)
    time.sleep(0.25)
    for key_type in ("rawKeyDown", "keyUp"):
        send_chrome_command(ws_url, "Input.dispatchKeyEvent", {
            "type": key_type, "key": "Delete", "code": "Delete",
            "windowsVirtualKeyCode": 46, "nativeVirtualKeyCode": 46,
        }, timeout=10)
    time.sleep(0.4)

    for index, paragraph in enumerate(paragraphs):
        if index:
            for key_type in ("rawKeyDown", "char", "keyUp"):
                params = {"type": key_type, "key": "Enter", "code": "Enter",
                          "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13}
                if key_type == "char":
                    params["text"] = "\r"
                send_chrome_command(ws_url, "Input.dispatchKeyEvent", params, timeout=10)
                time.sleep(0.03)
            time.sleep(0.12)
        send_chrome_command(ws_url, "Input.insertText", {"text": paragraph}, timeout=15)
        time.sleep(0.18)

    word_count = None
    deadline = time.time() + 20
    while time.time() < deadline:
        time.sleep(1.0)
        word_count = read_baijiahao_word_count(page)
        if word_count:
            break
    expected = sum(len(p) for p in paragraphs)
    if not word_count:
        raise RuntimeError("正文真实输入后百家号字数仍为 0，正文没进编辑器状态，拒绝继续发布")
    if word_count < expected * 0.5:
        raise RuntimeError("正文只进了一部分，百家号字数 %s 远低于预期 %s" % (word_count, expected))
    app_log("info", "baijiahao.body_typed", word_count=word_count, expected=expected, paragraphs=len(paragraphs))
    return {"ok": True, "word_count": word_count, "expected_chars": expected, "paragraphs": len(paragraphs)}


def _article_cover_keywords(article):
    """从文章标题和正文中提取用于封面匹配的关键词。"""
    text = ((article.get("title") or "") + " " + (article.get("content") or "")[:120]).strip()
    words = re.findall(r"[\u4e00-\u9fa5]{2,6}|[A-Za-z0-9]{3,}", text)
    stop_words = set(["一个", "一种", "我们", "他们", "这个", "那个", "可能", "因为", "所以", "但是", "如果", "如何", "什么", "没有", "不是", "可以", "需要", "文章", "点评", "热点"])
    result = []
    for w in words:
        if w in stop_words:
            continue
        if w not in result:
            result.append(w)
        if len(result) >= 8:
            break
    return result or [article.get("title", "")[:12]]


def _llm_cover_search_queries(article):
    """让模型读标题和正文开头，给封面想几个「主体 + 场景」搜图词。

    旧的标题正则切块经常截出半句话（如「俄大使感谢美」「亿张美驾照扫」），
    图库里根本搜不到对得上的照片，只能返回一批随机图。这里换成模型来选词，
    要求必须是图库常见的通用画面；失败时返回空列表，由调用方走旧兜底。
    """
    title = str(article.get("title") or "")
    lead = re.sub(r"\s+", " ", str(article.get("content") or ""))[:400]
    try:
        raw = call_glm_chat([
            {"role": "system", "content": (
                "你是中文自媒体的图片编辑，任务是给一篇文章的封面想搜图关键词。"
                "关键词必须写成「主体 + 场景」两三个词（如「电动汽车 充电桩」「消防员 灭火 现场」「法院 判决」），"
                "必须是图库里常见、真能搜到照片的通用画面；"
                "不要具体人名、机构名、地名、事件名、作品名（图库里没有对应照片）；"
                "不要抽象概念词（如「影响」「争议」「逻辑」「背后」）；"
                "不要任何政治、政党、政府、军队、领导人相关内容。"
                "从不同角度给 3 个贴合文章主题的候选词，按贴合程度从高到低排。"
                "只输出 JSON，不要解释。"
            )},
            {"role": "user", "content": (
                "文章标题：" + title + "\n正文开头：" + lead + "\n\n"
                '请输出 {"queries":["词1","词2","词3"]}'
            )},
        ], temperature=0.2, max_tokens=300, response_format={"type": "json_object"})
        text = str(raw or "").strip()
        if "{" in text and "}" in text:
            obj = json.loads(text[text.index("{"):text.rindex("}") + 1])
            out = []
            for q in (obj.get("queries") or [])[:4]:
                q = re.sub(r"\s+", " ", str(q or "")).strip()
                if 2 <= len(q) <= 30:
                    out.append(q)
            return out
    except Exception as exc:
        app_log("warn", "cover.llm_queries_failed", error=str(exc)[:150])
    return []


def _cover_search_queries(article):
    """封面搜图词总入口：LLM 词优先（过滤涉政/宣传物料词），标题切块兜底。"""
    candidate_ok = globals().get("_style_image_candidate_ok")
    queries = []
    for q in _llm_cover_search_queries(article):
        if callable(candidate_ok):
            ok, hit = candidate_ok({}, q)
            if not ok:
                app_log("info", "cover.llm_query_blocked", keyword=q, hit=hit)
                continue
        if q not in queries:
            queries.append(q)
    if not queries:
        # 兜底：旧的标题切块（不再追加「财经/社会/新闻」——那种泛词搜回来的
        # 图和文章毫无关系，正是「配图与主题不符」的主要来源）
        kws = _article_cover_keywords(article)
        for cand in (" ".join(kws[:2]), kws[0] if kws else ""):
            cand = str(cand or "").strip()
            if cand and cand not in queries:
                queries.append(cand)
    return queries[:4]


def _choose_cover_candidate(candidates, article, keyword, budget=5):
    """在图库候选里挑一张：逐张下载过视觉审核（涉政/海报/是否切题），返回第一张过审的。

    返回 (pick, note)：pick 为候选 dict 或 None；note 说明挑选方式。
    审核渠道不可用/单张下载失败时跳过该张；渠道整体异常时退回第一张（保发布不卡死）。
    """
    candidates = [c for c in (candidates or []) if c]
    if not candidates:
        return None, "no_candidates"
    review = globals().get("review_style_image_with_vision")
    download = globals().get("_download_material_image")
    if not callable(review) or not callable(download):
        return candidates[0], "review_unavailable"
    title = str(article.get("title") or "")
    lead = re.sub(r"\s+", " ", str(article.get("content") or ""))[:220]
    for cand in candidates[:budget]:
        try:
            data, mime = download(cand.get("src") or cand.get("url") or "")
        except Exception:
            continue
        try:
            passed, reason = review(data, mime, keyword, lead, topic="", title=title)
        except Exception as exc:
            # 视觉渠道故障不该把发布卡死：退回第一张，跟旧行为一致
            app_log("warn", "cover.review_error_pass_first", keyword=keyword, error=str(exc)[:120])
            return candidates[0], "review_error"
        if passed:
            return cand, str(reason or "")[:60]
        app_log("info", "cover.candidate_rejected", keyword=keyword,
                reason=str(reason or "")[:80], src=str(cand.get("src") or "")[:100])
    return None, "all_rejected"


def _toutiao_cover_keyword_queries(article):
    """为头条免费正版图片准备多轮搜索词：LLM 词优先，命中少时自动降级到泛化词。"""
    keywords = _article_cover_keywords(article)
    queries = []
    title = article.get("title", "")

    def add(value):
        value = re.sub(r"\s+", " ", str(value or "")).strip()
        if value and value not in queries:
            queries.append(value)

    # LLM 的「主体 + 场景」词最贴合主题，放最前面（内部已过滤涉政词，失败返回空）
    for q in _llm_cover_search_queries(article):
        add(q)

    add(" ".join(keywords[:3]))
    add(" ".join(keywords[:2]))
    for keyword in keywords[:5]:
        add(keyword)

    text = title + " " + (article.get("content") or "")[:300]
    if re.search(r"乒乓|国乒|削球|孙颖莎|王楚钦|樊振东|马龙|女乒|男乒", text):
        for fallback in ("乒乓", "乒乓球", "体育"):
            add(fallback)
    if re.search(r"足球|点球|范戴克|荷兰队|哈兰德|英超|世界杯|欧冠", text):
        for fallback in ("足球", "体育"):
            add(fallback)
    if re.search(r"高考|英语|字体|学校|学生|考试", text):
        for fallback in ("高考", "学习", "校园"):
            add(fallback)
    if re.search(r"电动车|空调|汽车|家电|品牌|消费", text):
        for fallback in ("生活", "消费", "科技"):
            add(fallback)

    add((title or "")[:12])
    add("热点")
    return [q for q in queries if q][:8]


def select_baijiahao_cover_image(article):
    """
    在百家号编辑页尝试从平台已有入口中选择一张与主题相关的封面图，不做本地上传。

    参数:
        article (dict): 文章数据，至少包含 ``title`` / ``content``。

    返回值:
        dict: 包含 ``ok``、``reason``、``steps`` 等字段，描述操作过程。

    异常:
        无。失败信息通过返回值的 ``ok=False`` 与 ``reason`` 表达。
    """
    page = get_target_chrome_page("baijiahao.baidu.com")
    keywords = _article_cover_keywords(article)
    # Step 1: 通过 JS 精确定位"选择封面"按钮（在 单图/三图 下方），返回其屏幕中心坐标
    locate_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.alt || el.title)) || '').trim();
      const findSizesBottom = () => {
        const nodes = Array.from(document.querySelectorAll('button,a,span,li,[role="button"],div'));
        const singles = [], triples = [];
        for (const el of nodes) {
          if (!visible(el)) continue;
          const t = textOf(el).replace(/\\s+/g, ' ');
          if (!t || t.length > 6) continue;
          const r = el.getBoundingClientRect();
          if (r.width > 220 || r.height > 80) continue;
          if (t === '单图') singles.push({el, r});
          else if (t === '三图') triples.push({el, r});
        }
        for (const a of singles) for (const b of triples) {
          if (Math.abs(a.r.top - b.r.top) < 30) return Math.max(a.r.bottom, b.r.bottom);
        }
        if (singles.length) return singles[0].r.bottom;
        if (triples.length) return triples[0].r.bottom;
        return null;
      };
      const sizesBottom = findSizesBottom();
      if (sizesBottom == null) return {ok:false, reason:'sizes_anchor_not_found'};
      // 在 sizes 行下方寻找包含"选择封面"文本的最大可视块（即用户说的"选择封面这么大"的按钮）
      const nodes = Array.from(document.querySelectorAll('div,section,a,button,li,[role="button"]'));
      const hits = [];
      for (const el of nodes) {
        if (!visible(el)) continue;
        const r = el.getBoundingClientRect();
        if (r.top <= sizesBottom + 2) continue;
        if (r.top > sizesBottom + 260) continue;
        const t = textOf(el).replace(/\s+/g, ' ');
        if (!/选择封面/.test(t)) continue;
        if (t.length > 12) continue;            // 避免命中含其它文字的父级包裹
        if (r.width < 80 || r.width > 260) continue;
        if (r.height < 60 || r.height > 200) continue;
        let score = 100;
        if (/^选择封面$/.test(t)) score += 60;
        if (r.width >= 150 && r.width <= 220) score += 30;
        score += Math.min(40, Math.round(r.width * r.height / 600));
        hits.push({el, score, x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2), top: Math.round(r.top), left: Math.round(r.left), w: Math.round(r.width), h: Math.round(r.height), text: t.slice(0,40)});
      }
      hits.sort((a,b) => b.score - a.score || a.top - b.top);
      const hit = hits[0];
      if (!hit) return {ok:false, reason:'choose_cover_block_not_found', sizesBottom, candidates: hits.length};
      // 找到候选元素后，先滚动到顶并把按钮居中入视口，再以最终 rect 作为点击坐标，
      // 否则 y 可能落到视口外导致 CDP 鼠标事件无效。
      window.scrollTo(0, 0);
      const targetEl = hit.el;
      try { targetEl.scrollIntoView({block:'center', inline:'center'}); } catch(_){}
      const r2 = targetEl.getBoundingClientRect();
      const inView = r2.top >= 0 && r2.bottom <= window.innerHeight && r2.left >= 0 && r2.right <= window.innerWidth;
      return {
        ok: true,
        x: Math.round(r2.left + r2.width/2),
        y: Math.round(r2.top + r2.height/2),
        top: Math.round(r2.top), left: Math.round(r2.left),
        w: Math.round(r2.width), h: Math.round(r2.height),
        text: hit.text,
        sizesBottom: Math.round(sizesBottom),
        candidates: hits.length,
        inView,
        viewport: {w: window.innerWidth, h: window.innerHeight}
      };
    })()
    """
    locate = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": locate_expr,
        "returnByValue": True,
    }, timeout=20)
    locate_val = locate.get("result", {}).get("result", {}).get("value") or {}
    app_log("info", "cover.locate_choose_button", state=locate_val)
    if not locate_val.get("ok"):
        return {"ok": False, "reason": locate_val.get("reason") or "未定位到选择封面按钮", "steps": [locate_val]}
    cx, cy = locate_val["x"], locate_val["y"]
    # 让目标 tab 进入前台，CDP 鼠标事件才会被命中元素的合成事件正确处理。
    try:
        send_chrome_command(page["webSocketDebuggerUrl"], "Page.bringToFront", {}, timeout=10)
    except Exception as exc:
        app_log("warn", "cover.bring_to_front_failed", error=str(exc))
    time.sleep(0.2)
    # 诊断：当前坐标处真实命中的元素
    elem_probe = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": "(()=>{const el=document.elementFromPoint(%d,%d); if(!el) return null; const r=el.getBoundingClientRect(); return {tag:el.tagName, cls:String(el.className||'').slice(0,80), text:String(el.innerText||el.textContent||'').trim().slice(0,40), w:Math.round(r.width), h:Math.round(r.height), top:Math.round(r.top), left:Math.round(r.left)};})()" % (cx, cy),
        "returnByValue": True,
    }, timeout=10)
    app_log("info", "cover.element_at_point", point={"x": cx, "y": cy}, hit=elem_probe.get("result", {}).get("result", {}).get("value"))
    # 真人化的鼠标动作序列：远离 → 进入 → 短暂悬停 → 按下 → 抬起
    send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
        "type": "mouseMoved", "x": max(0, cx - 60), "y": max(0, cy - 40), "button": "none"
    }, timeout=10)
    time.sleep(0.12)
    send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
        "type": "mouseMoved", "x": cx, "y": cy, "button": "none"
    }, timeout=10)
    time.sleep(0.18)
    send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
        "type": "mousePressed", "x": cx, "y": cy, "button": "left", "buttons": 1, "clickCount": 1
    }, timeout=10)
    time.sleep(0.09)
    send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
        "type": "mouseReleased", "x": cx, "y": cy, "button": "left", "buttons": 0, "clickCount": 1
    }, timeout=10)
    app_log("info", "cover.cdp_click_choose", x=cx, y=cy, w=locate_val.get("w"), h=locate_val.get("h"))
    time.sleep(2.5)
    # 诊断：点击后页面短文本指纹（用于判断面板是否真的打开）
    after_probe = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": "Array.from(new Set(Array.from(document.querySelectorAll('button,a,span,li,[role=\"button\"],div')).map(el=>{try{const s=getComputedStyle(el); const r=el.getBoundingClientRect(); if(r.width<=0||r.height<=0||s.display==='none'||s.visibility==='hidden') return ''; const t=String(el.innerText||el.textContent||'').trim().replace(/\\s+/g,' '); if(!t||t.length>20) return ''; return t;}catch(_){return '';}}).filter(Boolean))).slice(0,40)",
        "returnByValue": True,
    }, timeout=10)
    app_log("info", "cover.after_click_texts", texts=after_probe.get("result", {}).get("result", {}).get("value"))
    # Step 2: 进入 AI封图 流程
    keywords = _article_cover_keywords(article)
    expression = """
    (async () => {
      const keywords = %s;
      const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.alt || el.title)) || '').trim();
      const fireClick = el => {
        if (!visible(el)) return false;
        el.scrollIntoView({block:'center', inline:'center'});
        const r = el.getBoundingClientRect();
        const cx = r.left + r.width/2, cy = r.top + r.height/2;
        const opts = {bubbles:true, cancelable:true, view:window, button:0, clientX:cx, clientY:cy, pointerType:'mouse', pointerId:1, isPrimary:true};
        try { el.dispatchEvent(new PointerEvent('pointerover', opts)); } catch(_){}
        try { el.dispatchEvent(new PointerEvent('pointerenter', opts)); } catch(_){}
        try { el.dispatchEvent(new PointerEvent('pointerdown', opts)); } catch(_){}
        el.dispatchEvent(new MouseEvent('mousedown', opts));
        try { el.dispatchEvent(new PointerEvent('pointerup', opts)); } catch(_){}
        el.dispatchEvent(new MouseEvent('mouseup', opts));
        el.dispatchEvent(new MouseEvent('click', opts));
        try { if (typeof el.click === 'function') el.click(); } catch(_){}
        window.__lastClickRect = {x: Math.round(cx), y: Math.round(cy), w: Math.round(r.width), h: Math.round(r.height)};
        return true;
      };
      const clickByText = (patterns, opts = {}) => {
        const nodes = Array.from(document.querySelectorAll('button,a,span,li,[role="button"],div'));
        const hits = nodes.map(el => {
          const t = textOf(el).replace(/\s+/g, ' ');
          const cls = String(el.className || '');
          const desc = [t, el.getAttribute('aria-label') || '', el.getAttribute('title') || '', cls].join(' ');
          if (!visible(el)) return null;
          if (t.length > (opts.maxText || 36)) return null;
          if (/图文\s*视频\s*动态|百家号平台服务协议|AI成片/.test(t)) return null;
          if (/创作声明|采用AI生成内容|来源说明/.test(t)) return null;
          const matched = patterns.some(p => p.test(desc));
          if (!matched) return null;
          const r = el.getBoundingClientRect();
          if (opts.belowTop && r.top < opts.belowTop) return null;
          let score = 0;
          if (/^(封面|添加封面|选择封面|设置封面|封面设置)$/.test(t)) score += 90;
          if (/封面/.test(desc)) score += 50;
          if (/推荐|图库|正文|图片|配图|素材/.test(desc)) score += 20;
          if (/上传|本地/.test(desc)) score -= 100;
          if (r.width >= 20 && r.height >= 20) score += 10;
          if (r.top > 260) score += 15;
          return {el, text:t.slice(0,60), score, top: Math.round(r.top)};
        }).filter(Boolean).sort((a,b) => b.score - a.score);
        const hit = hits.find(v => v.score > 0);
        if (!hit) return null;
        fireClick(hit.el);
        return {text: hit.text, score: hit.score, top: hit.top};
      };
      const scrollDown = async () => {
        window.dispatchEvent(new WheelEvent('wheel', {deltaY: 850, bubbles: true, cancelable: true}));
        window.scrollBy(0, 850);
        const scrollers = Array.from(document.querySelectorAll('main,section,div')).filter(el => {
          const s = getComputedStyle(el);
          return /(auto|scroll)/.test(s.overflowY) && el.scrollHeight > el.clientHeight + 120;
        }).sort((a,b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight));
        scrollers.slice(0, 4).forEach(el => { el.scrollTop += 850; });
        await sleep(550);
      };
      const clickCoverArea = () => {
        const nodes = Array.from(document.querySelectorAll('button,a,div,section,li,[role="button"]'));
        const hits = nodes.map(el => {
          if (!visible(el)) return null;
          const r = el.getBoundingClientRect();
          const t = textOf(el).replace(/\s+/g, ' ');
          const cls = String(el.className || '');
          const desc = [t, el.getAttribute('aria-label') || '', el.getAttribute('title') || '', cls].join(' ');
          if (r.top < 180) return null;
          if (/图文\s*视频\s*动态|创作声明|采用AI生成内容|来源说明|百家号平台服务协议/.test(t)) return null;
          if (/上传|本地/.test(desc)) return null;
          let score = 0;
          if (/封面|cover/i.test(desc)) score += 70;
          if (/添加|选择|设置|更换/.test(desc)) score += 20;
          if (r.width >= 120 && r.height >= 70) score += 25;
          if (t.length <= 40) score += 10;
          return {el, score, text:t.slice(0,60), top:Math.round(r.top), size:Math.round(r.width)+'x'+Math.round(r.height)};
        }).filter(Boolean).sort((a,b) => b.score - a.score);
        const hit = hits.find(v => v.score >= 60);
        if (!hit) return null;
        fireClick(hit.el);
        return {text:hit.text, score:hit.score, top:hit.top, size:hit.size};
      };
      const scoreImage = img => {
        if (!visible(img)) return null;
        const r = img.getBoundingClientRect();
        if (r.width < 80 || r.height < 50) return null;
        const near = textOf(img.closest('li,div,section,article') || img.parentElement || img);
        const desc = [img.alt || '', img.title || '', img.src || '', near].join(' ');
        if (/avatar|logo|icon|emoji|data:image\/svg/i.test(desc)) return null;
        let score = Math.min(30, Math.round((r.width * r.height) / 8000));
        keywords.forEach(k => { if (k && desc.indexOf(k) !== -1) score += 40; });
        if (/封面|推荐|图库|配图|正文/.test(desc)) score += 15;
        return {img, score, desc: desc.slice(0,120), w: Math.round(r.width), h: Math.round(r.height)};
      };
      const selectBestImage = () => {
        const candidates = Array.from(document.querySelectorAll('img')).map(scoreImage).filter(Boolean).sort((a,b) => b.score - a.score);
        const best = candidates[0];
        if (!best || best.score < 20) return null;
        const target = best.img.closest('li,button,a,div,[role="button"]') || best.img;
        fireClick(target);
        return {score: best.score, desc: best.desc, size: best.w + 'x' + best.h};
      };
      const confirmSelection = async () => {
        for (let i = 0; i < 8; i++) {
          const ok = clickByText([/^(确定|完成|使用|保存|应用|选用)$/, /(设为|作为).*封面/, /确认选择/], {maxText: 24});
          if (ok) return ok;
          await sleep(300);
        }
        return null;
      };
      const setTextValue = (el, value) => {
        if (!el) return false;
        el.focus();
        if (el.isContentEditable) {
          const range = document.createRange();
          range.selectNodeContents(el);
          const sel = window.getSelection();
          sel.removeAllRanges();
          sel.addRange(range);
          document.execCommand('delete', false, null);
          document.execCommand('insertText', false, value);
        } else if ('value' in el) {
          const proto = Object.getPrototypeOf(el);
          const setter = Object.getOwnPropertyDescriptor(proto, 'value') && Object.getOwnPropertyDescriptor(proto, 'value').set;
          if (setter) setter.call(el, value); else el.value = value;
        } else {
          el.textContent = value;
        }
        el.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'insertText', data:value}));
        el.dispatchEvent(new Event('change', {bubbles:true}));
        return true;
      };
      const findAiPromptInput = () => {
        const nodes = Array.from(document.querySelectorAll('textarea,input,[contenteditable="true"]'));
        const candidates = nodes.map(el => {
          if (!visible(el)) return null;
          const r = el.getBoundingClientRect();
          const desc = [el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || '', String(el.className || '')].join(' ');
          let score = 0;
          if (/关键词|描述|主题|请输入|封面|AI|提示词|prompt/i.test(desc)) score += 80;
          if (r.top > 120) score += 10;
          if (r.width > 180 && r.height > 24) score += 20;
          if (/搜索/.test(desc)) score -= 30;
          return {el, score, desc: desc.slice(0,80), top: Math.round(r.top)};
        }).filter(Boolean).sort((a,b) => b.score - a.score);
        return candidates[0] || null;
      };
      const keywordText = keywords.slice(0, 4).join(' ');
      const scrollActivePanel = async () => {
        const panels = Array.from(document.querySelectorAll('.cheetah-modal, .cheetah-drawer, .ant-modal, .ant-drawer, [role="dialog"], div')).filter(el => {
          if (!visible(el)) return false;
          const r = el.getBoundingClientRect();
          const s = getComputedStyle(el);
          return r.width > 240 && r.height > 160 && (/(auto|scroll)/.test(s.overflowY) || el.scrollHeight > el.clientHeight + 80);
        }).sort((a,b) => (b.getBoundingClientRect().width * b.getBoundingClientRect().height) - (a.getBoundingClientRect().width * a.getBoundingClientRect().height));
        (panels[0] || document.scrollingElement || document.documentElement).scrollTop += 420;
        await sleep(500);
      };
      const visibleShortTexts = () => Array.from(new Set(Array.from(document.querySelectorAll('button,a,span,li,[role="button"],div')).map(el => {
        if (!visible(el)) return '';
        const t = textOf(el).replace(/\s+/g, ' ');
        if (!t || t.length > 30) return '';
        if (/创作声明|采用AI生成内容|来源说明|百家号平台服务协议/.test(t)) return '';
        return t;
      }).filter(Boolean))).slice(0, 80);
      const clickAiCoverEntry = async () => {
        const patterns = [/^AI\s*封图$/, /^AI\s*封面$/, /^智能封面$/, /^AI\s*作图$/, /^AI\s*绘图$/, /^生成封面$/, /AI封图/, /AI封面/, /智能封面/];
        for (let i = 0; i < 12; i++) {
          const hit = clickByText(patterns, {maxText: 30});
          if (hit) return {...hit, pass:i};
          await scrollActivePanel();
        }
        return null;
      };

      const steps = [];
      // 百家号封面区通常在正文编辑器下方，需要像真人一样逐屏下滑才能出现。
      window.scrollTo(0, 0);
      await sleep(300);
      let coverEntry = null;
      for (let i = 0; i < 8; i++) {
        coverEntry = clickByText([/添加封面/, /选择封面/, /设置封面/, /封面设置/, /^封面$/], {maxText: 28, belowTop: 180});
        if (coverEntry) {
          steps.push({action:'click_cover_entry', hit:coverEntry, scrollPass:i});
          break;
        }
        await scrollDown();
        steps.push({action:'scroll_down', pass:i, y: Math.round(window.scrollY || document.documentElement.scrollTop || 0)});
      }

      let aiTab = null;
      let image = null;
      if (coverEntry) {
        await sleep(600);
        const coverArea = clickCoverArea();
        if (coverArea) {
          steps.push({action:'click_cover_area', hit:coverArea});
          await sleep(1200);
        } else {
          steps.push({action:'cover_area_not_found'});
        }
        // 注意：Python 端已在进入此脚本前用 CDP 真实鼠标点击了"选择封面"按钮，
        // 因此此处不再做"选择封面"的 JS dispatch 点击。
        // 真正的"选择封面"按钮位于"单图/三图"切换按钮下方，需要先定位 sizes 锚点。
        const findSizesAnchorBottom = () => {
          const nodes = Array.from(document.querySelectorAll('button,a,span,li,[role="button"],div'));
          const singles = [], triples = [];
          for (const el of nodes) {
            if (!visible(el)) continue;
            const t = textOf(el).replace(/\s+/g, ' ');
            if (!t || t.length > 6) continue;
            const r = el.getBoundingClientRect();
            if (r.width < 24 || r.height < 18 || r.width > 220 || r.height > 80) continue;
            if (t === '单图') singles.push({el, r});
            else if (t === '三图') triples.push({el, r});
          }
          // 优先找"单图"和"三图"水平相邻、垂直接近的一对
          for (const a of singles) {
            for (const b of triples) {
              if (Math.abs(a.r.top - b.r.top) < 30 && Math.abs(a.r.left - b.r.left) < 320) {
                return {bottom: Math.max(a.r.bottom, b.r.bottom), left: Math.min(a.r.left, b.r.left), right: Math.max(a.r.right, b.r.right)};
              }
            }
          }
          if (singles.length) return {bottom: singles[0].r.bottom, left: singles[0].r.left, right: singles[0].r.right};
          if (triples.length) return {bottom: triples[0].r.bottom, left: triples[0].r.left, right: triples[0].r.right};
          return null;
        };
        const findClickableAncestor = (el) => {
          let cur = el;
          for (let i = 0; i < 6 && cur; i++) {
            const tag = (cur.tagName || '').toLowerCase();
            const role = cur.getAttribute && cur.getAttribute('role');
            const cls = String(cur.className || '');
            if (tag === 'button' || tag === 'a' || role === 'button') return cur;
            if (/btn|button|cover-btn|choose|select|action/i.test(cls)) return cur;
            if (cur.onclick) return cur;
            cur = cur.parentElement;
          }
          return el;
        };
        const clickChooseCoverBelow = (anchor) => {
          const nodes = Array.from(document.querySelectorAll('button,a,span,li,[role="button"],div,p'));
          const hits = [];
          for (const el of nodes) {
            if (!visible(el)) continue;
            const t = textOf(el).replace(/\s+/g, ' ');
            if (!t || t.length > 12) continue;
            if (!/选择封面/.test(t)) continue;
            const r = el.getBoundingClientRect();
            if (anchor && r.top < anchor.bottom + 4) continue;
            // 跳过 sizes 切换栏正中的"选择封面"标签：要求与 sizes anchor 距离 > 12px，
            // 否则它通常是面板头部文字而非真正按钮。
            if (anchor && (r.top - anchor.bottom) < 12) continue;
            let score = 100;
            if (/^选择封面$/.test(t)) score += 50;
            if (r.width >= 60 && r.height >= 24) score += 20;
            if (r.height >= 32 && r.height <= 60) score += 30;
            if (anchor) {
              const dx = Math.abs((r.left + r.width/2) - (anchor.left + (anchor.right-anchor.left)/2));
              if (dx < 200) score += 25;
            }
            hits.push({el, score, text: t.slice(0,40), top: Math.round(r.top), left: Math.round(r.left), w: Math.round(r.width), h: Math.round(r.height)});
          }
          // 优先选 top 最大、即最靠下方的；得分相同时如此
          hits.sort((a,b) => (b.score - a.score) || (b.top - a.top));
          const hit = hits[0];
          if (!hit) return null;
          const target = findClickableAncestor(hit.el);
          fireClick(target);
          return {text: hit.text, score: hit.score, top: hit.top, left: hit.left, size: hit.w + 'x' + hit.h, ancestor: (target.tagName||'').toLowerCase() + '.' + String(target.className||'').slice(0,40)};
        };
        const sizesAnchor = findSizesAnchorBottom();
        if (sizesAnchor) {
          steps.push({action:'sizes_anchor', bottom: Math.round(sizesAnchor.bottom), left: Math.round(sizesAnchor.left), right: Math.round(sizesAnchor.right)});
        } else {
          steps.push({action:'sizes_anchor_not_found'});
        }
        const chooseCover = clickChooseCoverBelow(sizesAnchor) || clickByText([/^选择封面$/, /选择封面/], {maxText: 12, belowTop: sizesAnchor ? sizesAnchor.bottom + 4 : 320});
        if (chooseCover) {
          steps.push({action:'click_choose_cover_below_sizes', hit:chooseCover, sizesBottom: sizesAnchor ? Math.round(sizesAnchor.bottom) : null});
          await sleep(1500);
        } else {
          steps.push({action:'choose_cover_not_found', sizesBottom: sizesAnchor ? Math.round(sizesAnchor.bottom) : null});
          await sleep(800);
        }
        // 文本"选择封面"通常只是面板小标题。真正的入口是它下方的大块上传/选图区——
        // 通常没有文字，需要按位置/尺寸点击。
        const clickCoverDropZone = (anchor) => {
          if (!anchor) return null;
          const nodes = Array.from(document.querySelectorAll('div,section,a,button,[role="button"]'));
          const hits = [];
          for (const el of nodes) {
            if (!visible(el)) continue;
            const r = el.getBoundingClientRect();
            if (r.top < anchor.bottom + 8) continue;
            if (r.top > anchor.bottom + 240) continue;
            // 必须横向覆盖 sizes anchor 中心，避免点到右侧"检测建议/素材推荐"等无关 footer
            const ax = (anchor.left + anchor.right) / 2;
            if (r.left > ax || r.right < ax) continue;
            if (r.width < 120 || r.height < 80) continue;
            const t = textOf(el).replace(/\s+/g, ' ');
            if (t.length > 24) continue;
            if (/优质封面有助于|查看封面展示|检测建议|素材推荐|意见反馈|AI助手/.test(t)) continue;
            const cls = String(el.className || '');
            if (/footer|sidebar|right|tools/i.test(cls)) continue;
            let score = 0;
            score += Math.min(40, Math.round(r.width * r.height / 12000));
            if (/upload|drop|cover|add|empty|placeholder|item/i.test(cls)) score += 50;
            if (r.height >= 100 && r.height <= 220) score += 30;
            if (score <= 0) continue;
            hits.push({el, score, top: Math.round(r.top), left: Math.round(r.left), w: Math.round(r.width), h: Math.round(r.height), cls: cls.slice(0,60), text: t.slice(0,40)});
          }
          hits.sort((a,b) => b.score - a.score);
          const hit = hits[0];
          if (!hit) return null;
          fireClick(hit.el);
          return {score: hit.score, top: hit.top, left: hit.left, size: hit.w + 'x' + hit.h, cls: hit.cls, text: hit.text};
        };
        const dropZone = clickCoverDropZone(sizesAnchor);
        if (dropZone) {
          steps.push({action:'click_cover_dropzone', hit: dropZone});
          await sleep(1500);
        } else {
          steps.push({action:'cover_dropzone_not_found'});
        }
        aiTab = await clickAiCoverEntry();
        if (aiTab) {
          steps.push({action:'click_ai_cover', hit:aiTab});
          await sleep(2500);
        } else {
          steps.push({action:'ai_cover_visible_texts', texts: visibleShortTexts()});
          return {ok:false, reason:'已打开封面设置，但未找到 AI封图 入口', keywords, steps};
        }

        let inputHit = null;
        for (let i = 0; i < 8; i++) {
          inputHit = findAiPromptInput();
          if (inputHit && inputHit.score > 0) break;
          await sleep(400);
        }
        if (!inputHit) return {ok:false, reason:'未找到 AI封图 关键词输入框', keywords, steps};
        // 把输入框居中入视口，并将屏幕坐标记到 window，供 Python 端用 CDP 鼠标+键盘输入
        try { inputHit.el.scrollIntoView({block:'center', inline:'center'}); } catch(_){}
        await sleep(200);
        const inR = inputHit.el.getBoundingClientRect();
        const inputCenter = {x: Math.round(inR.left + inR.width/2), y: Math.round(inR.top + inR.height/2)};
        steps.push({action:'locate_ai_keyword_input', x:inputCenter.x, y:inputCenter.y, keyword:keywordText});
        return {ok:false, reason:'__cdp_input_required__', keywords, steps, aiInput: inputCenter, keywordText};
        const generateHit = clickByText([/^生成$/, /^生成封面$/, /^开始生成$/, /^立即生成$/], {maxText: 12});
        if (generateHit) {
          steps.push({action:'click_generate', hit:generateHit});
          await sleep(5500);
        } else {
          // 有些版本输入关键词后会自动生成/展示推荐图，不强制失败。
          steps.push({action:'generate_button_not_found'});
          await sleep(2500);
        }

        for (let i = 0; i < 8; i++) {
          image = selectBestImage();
          if (image) break;
          await sleep(800);
        }
      } else {
        // 如果平台已自动展开了图片选择区，直接试选一次。
        image = selectBestImage();
      }

      if (!image) return {ok:false, reason:'AI封图未生成或未找到可选封面图片', keywords, steps};
      steps.push({action:'select_image', image});
      await sleep(600);
      const confirm = await confirmSelection();
      if (confirm) steps.push({action:'confirm', hit:confirm});
      return {ok:true, keywords, selected:image, confirmed:!!confirm, steps, lastClick: window.__lastClickRect || null};
    })()
    """ % json.dumps(keywords, ensure_ascii=False)
    result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": expression,
        "returnByValue": True,
        "awaitPromise": True,
    }, timeout=120)
    value = result.get("result", {}).get("result", {}).get("value") or {"ok": False, "reason": "CDP 无返回"}
    if value.get("reason") != "__cdp_input_required__":
        return value
    # 走 CDP 真实鼠标 + 键盘输入到 AI封图 关键词框，然后继续生成/选图/确定
    ai_input = value.get("aiInput") or {}
    keyword_text = value.get("keywordText") or ""
    cx, cy = ai_input.get("x"), ai_input.get("y")
    if cx is None or cy is None:
        return {"ok": False, "reason": "未获得 AI关键词输入框坐标", "steps": value.get("steps") or []}
    app_log("info", "cover.ai_input_locate", x=cx, y=cy, keyword=keyword_text)
    # 点击输入框
    send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {"type":"mouseMoved","x":cx,"y":cy,"button":"none"}, timeout=10)
    time.sleep(0.12)
    send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {"type":"mousePressed","x":cx,"y":cy,"button":"left","buttons":1,"clickCount":1}, timeout=10)
    time.sleep(0.06)
    send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {"type":"mouseReleased","x":cx,"y":cy,"button":"left","buttons":0,"clickCount":1}, timeout=10)
    time.sleep(0.4)
    # 用 Input.insertText 输入文字（会触发 React onChange）
    send_chrome_command(page["webSocketDebuggerUrl"], "Input.insertText", {"text": keyword_text}, timeout=10)
    app_log("info", "cover.ai_input_filled", text=keyword_text)
    time.sleep(0.8)
    # 继续生成 / 选图 / 确定
    continue_expr = """
    (async () => {
      const keywords = %s;
      const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
      const visible = el => { if (!el) return false; const r = el.getBoundingClientRect(); const s = getComputedStyle(el); return r.width>0 && r.height>0 && s.display!=='none' && s.visibility!=='hidden'; };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.alt || el.title)) || '').trim();
      const fireClick = el => {
        if (!visible(el)) return false;
        el.scrollIntoView({block:'center', inline:'center'});
        const r = el.getBoundingClientRect();
        const cx = r.left + r.width/2, cy = r.top + r.height/2;
        const opts = {bubbles:true, cancelable:true, view:window, button:0, clientX:cx, clientY:cy, pointerType:'mouse', pointerId:1, isPrimary:true};
        try { el.dispatchEvent(new PointerEvent('pointerdown', opts)); } catch(_){}
        el.dispatchEvent(new MouseEvent('mousedown', opts));
        try { el.dispatchEvent(new PointerEvent('pointerup', opts)); } catch(_){}
        el.dispatchEvent(new MouseEvent('mouseup', opts));
        el.dispatchEvent(new MouseEvent('click', opts));
        try { if (typeof el.click === 'function') el.click(); } catch(_){}
        return true;
      };
      const clickByText = (patterns, opts={}) => {
        const nodes = Array.from(document.querySelectorAll('button,a,span,li,[role="button"],div'));
        const hits = nodes.map(el => {
          const t = textOf(el).replace(/\\s+/g,' ');
          if (!visible(el)) return null;
          if (t.length > (opts.maxText || 24)) return null;
          if (!patterns.some(p => p.test(t))) return null;
          const r = el.getBoundingClientRect();
          let score = 100;
          if (r.width >= 40 && r.height >= 24) score += 20;
          return {el, score, text:t.slice(0,40), top:Math.round(r.top)};
        }).filter(Boolean).sort((a,b) => b.score - a.score);
        const hit = hits[0]; if (!hit) return null;
        fireClick(hit.el);
        return {text:hit.text, score:hit.score, top:hit.top};
      };
      const steps = [];
      const generateHit = clickByText([/^生成$/, /^生成封面$/, /^开始生成$/, /^立即生成$/], {maxText:12});
      if (generateHit) { steps.push({action:'click_generate', hit:generateHit}); await sleep(5500); }
      else { steps.push({action:'generate_button_not_found'}); await sleep(2500); }
      const scoreImage = img => {
        if (!visible(img)) return null;
        const r = img.getBoundingClientRect();
        if (r.width < 80 || r.height < 50) return null;
        const near = textOf(img.closest('li,div,section,article') || img.parentElement || img);
        const desc = [img.alt || '', img.title || '', img.src || '', near].join(' ');
        if (/avatar|logo|icon|emoji|data:image\\/svg/i.test(desc)) return null;
        let score = Math.min(30, Math.round((r.width * r.height) / 8000));
        keywords.forEach(k => { if (k && desc.indexOf(k) !== -1) score += 40; });
        if (/封面|推荐|图库|配图|正文/.test(desc)) score += 15;
        return {img, score, desc: desc.slice(0,120), w: Math.round(r.width), h: Math.round(r.height)};
      };
      const selectBestImage = () => {
        const candidates = Array.from(document.querySelectorAll('img')).map(scoreImage).filter(Boolean).sort((a,b) => b.score - a.score);
        const best = candidates[0];
        if (!best || best.score < 20) return null;
        const target = best.img.closest('li,button,a,div,[role="button"]') || best.img;
        fireClick(target);
        return {score: best.score, desc: best.desc, size: best.w + 'x' + best.h};
      };
      let image = null;
      for (let i = 0; i < 8; i++) {
        image = selectBestImage();
        if (image) break;
        await sleep(800);
      }
      if (!image) return {ok:false, reason:'AI封图未生成或未找到可选封面图片', keywords, steps};
      steps.push({action:'select_image', image});
      await sleep(600);
      let confirm = null;
      for (let i = 0; i < 8; i++) {
        confirm = clickByText([/^(确定|完成|使用|保存|应用|选用)$/, /(设为|作为).*封面/, /确认选择/], {maxText:24});
        if (confirm) break;
        await sleep(300);
      }
      if (confirm) steps.push({action:'confirm', hit:confirm});
      return {ok:true, keywords, selected:image, confirmed:!!confirm, steps};
    })()
    """ % json.dumps(keywords, ensure_ascii=False)
    cont = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": continue_expr,
        "returnByValue": True,
        "awaitPromise": True,
    }, timeout=120)
    cont_val = cont.get("result", {}).get("result", {}).get("value") or {"ok": False, "reason": "CDP 无返回"}
    # 合并步骤
    merged_steps = list(value.get("steps") or [])
    merged_steps.extend(cont_val.get("steps") or [])
    cont_val["steps"] = merged_steps
    return cont_val


def _pick_baijiahao_body_cover(page, article, risk_level, eval_on_page):
    """
    封面优先用「正文/本地上传」tab 里已插进正文的配图。

    正文插图在插入前都过了视觉审核（涉政/海报/是否切题），拿它当封面相关性最有保障——
    这和公众号 select_weixin_cover_image 的「从正文选择」优先是同一套思路。
    只点真正的图片卡（尺寸够大、不在「本地上传」区），绝不碰「点击本地上传」——
    那会弹出 OS 文件选择框，把整个自动化流程挂死。

    参数:
        page: 编辑页元信息。
        article: dict，文章数据（正文里可能已插图）。
        risk_level: 风控等级，控制点击节奏。
        eval_on_page: 复用调用方的页面求值函数。

    返回值:
        dict，ok=True 表示已选中一张正文图（确定按钮已出现 (N)）；失败带 reason。
    """
    body_probe_expr = """
    (() => {
      const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
      const txt = el => String((el.innerText || el.textContent || '') || '').trim().replace(/\\s+/g, ' ');
      const modal = Array.from(document.querySelectorAll('[class*="modal"],[role="dialog"]')).filter(vis)
        .filter(el => /免费正版图库|封面预览|正文\\/本地上传/.test(txt(el)))
        .sort((a, b) => b.getBoundingClientRect().width - a.getBoundingClientRect().width)[0];
      if (!modal) return {ok: false, reason: 'no_modal'};
      // 「正文/本地上传」是默认 tab；正文里插过图时图片卡会列在「点击本地上传」上方/旁边。
      // 排除上传占位：上传区祖先容器的 class 带 upload/local，且占位图标尺寸小。
      const imgs = Array.from(modal.querySelectorAll('img')).filter(vis).map(el => {
        const r = el.getBoundingClientRect();
        let inUpload = false;
        if (el.closest('[class*="upload" i], [class*="local" i]')) inUpload = true;
        return {w: r.width, h: r.height, x: r.left + r.width / 2, y: r.top + r.height / 2,
                top: r.top, src: el.currentSrc || el.src || '', inUpload};
      }).filter(i => i.w >= 120 && i.h >= 80 && i.top > 140 && !i.inUpload && i.src);
      imgs.sort((a, b) => a.top - b.top);
      // tab 标题里的计数（「正文/本地上传(1)」）也算数：正文明明有图、只是图片卡还在渲染时，
      // 靠它能判定「正文有图」，多等几轮而不是直接判失败去走 AI 封面。
      const tabHit = Array.from(modal.querySelectorAll('*')).filter(vis)
        .map(txt).find(t => /^正文\\/本地上传\\(\\d+\\)$/.test(t));
      const tabCount = tabHit ? parseInt(String(tabHit).replace(/\\D+/g, ''), 10) || 0 : 0;
      return {ok: imgs.length > 0, count: imgs.length, tabCount: tabCount, first: imgs[0] || null};
    })()
    """
    # 正文图优先：弹窗刚打开时正文图卡常还在异步渲染，只探一次会误判「没有可用图片」
    # 而误走 AI 封面（实测 21:36 事故）。这里最多等 ~12 秒，看到图片卡或 tab 计数>0 就停。
    state = {}
    deadline = time.time() + 12
    while True:
        state = eval_on_page(body_probe_expr, timeout=15) or {}
        if (state.get("ok") and state.get("first")) or (state.get("tabCount") or 0) > 0:
            break
        if time.time() >= deadline:
            break
        time.sleep(1.2)
    if not (state or {}).get("ok") or not state.get("first"):
        return {"ok": False, "reason": "正文 tab 里没有可用图片: %s" % str((state or {}).get("reason") or "")[:80]}
    first = state["first"]
    human_chrome_click(page, first["x"], first["y"], risk_level)
    time.sleep(1.5)
    picked = eval_on_page("""
    (() => {
      const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
      const txt = el => String((el.innerText || el.textContent || '') || '').trim().replace(/\\s+/g, ' ');
      const btn = Array.from(document.querySelectorAll('button')).filter(vis)
        .find(e => /^确定\\s*\\(\\d+\\)$/.test(txt(e)));
      return btn ? {selected: true, text: txt(btn)} : {selected: false};
    })()
    """, timeout=15) or {}
    if not picked.get("selected"):
        return {"ok": False, "reason": "点击正文图后未进入已选状态"}
    return {"ok": True, "via": "body_image", "src": str(first.get("src") or "")[:120],
            "count": state.get("count"), "confirm": picked.get("text")}


def _pick_baijiahao_stock_cover(page, article, risk_level, eval_on_page):
    """
    在已打开的封面弹窗里，改走「免费正版图库」：LLM 搜图词 -> 候选逐张视觉审核 -> 选第一张过审的。

    参数:
        page: 编辑页元信息。
        article: dict，用于提取搜索关键词与审核上下文。
        risk_level: 风控等级，控制点击节奏。
        eval_on_page: 复用调用方的页面求值函数。

    返回值:
        dict，包含 ok、keyword、imgCount、review 等；ok=False 时带 reason。

    异常:
        无；失败通过返回值表达，交给调用方决定是否中止发布。
    """
    tab = eval_on_page("""
    (() => {
      const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
      const txt = el => String((el.innerText || el.textContent || '') || '').trim().replace(/\\s+/g, ' ');
      const el = Array.from(document.querySelectorAll('[role="tab"],[class*="tabs-tab-btn"],div,span')).filter(vis)
        .find(e => /^免费正版图库(\\(\\d+\\))?$/.test(txt(e)));
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return {x: r.left + r.width / 2, y: r.top + r.height / 2, text: txt(el)};
    })()
    """, timeout=15)
    if not tab:
        return {"ok": False, "reason": "封面弹窗里没找到「免费正版图库」tab"}
    human_chrome_click(page, tab["x"], tab["y"], risk_level)
    time.sleep(1.5)

    search_expr = """
    (() => {
      const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
      const el = Array.from(document.querySelectorAll('input')).filter(vis)
        .find(e => /关键词|图片素材|搜索/.test(e.getAttribute('placeholder') || ''));
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return {x: r.left + r.width / 2, y: r.top + r.height / 2};
    })()
    """
    result_expr = """
    (() => {
      const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
      const txt = el => String((el.innerText || el.textContent || '') || '').trim().replace(/\\s+/g, ' ');
      const modal = Array.from(document.querySelectorAll('[class*="modal"],[role="dialog"]')).filter(vis)
        .filter(el => /免费正版图库|封面预览/.test(txt(el)))
        .sort((a, b) => b.getBoundingClientRect().width - a.getBoundingClientRect().width)[0];
      if (!modal) return {count: 0};
      const imgs = Array.from(modal.querySelectorAll('img')).filter(vis).map(el => {
        const r = el.getBoundingClientRect();
        return {w: r.width, h: r.height, x: r.left + r.width / 2, y: r.top + r.height / 2, top: r.top,
                src: el.currentSrc || el.src || ''};
      }).filter(i => i.w >= 90 && i.h >= 60 && i.top > 140 && i.src);
      imgs.sort((a, b) => a.top - b.top);
      return {count: imgs.length, first: imgs[0] || null, candidates: imgs.slice(0, 8)};
    })()
    """
    confirm_count_expr = """
    (() => {
      const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
      const txt = el => String((el.innerText || el.textContent || '') || '').trim().replace(/\\s+/g, ' ');
      const btn = Array.from(document.querySelectorAll('button')).filter(vis)
        .find(e => /^确定\\s*\\(\\d+\\)$/.test(txt(e)));
      return btn ? {selected: true, text: txt(btn)} : {selected: false};
    })()
    """

    keywords = _cover_search_queries(article)
    last_candidates = []
    last_keyword = ""
    for keyword in keywords:
        box = eval_on_page(search_expr, timeout=15)
        if not box:
            return {"ok": False, "reason": "图库 tab 里没找到搜索框"}
        human_chrome_click(page, box["x"], box["y"], risk_level)
        time.sleep(0.4)
        # 清掉上一轮的词：全选后直接覆盖输入
        send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchKeyEvent", {
            "type": "keyDown", "key": "a", "code": "KeyA", "windowsVirtualKeyCode": 65,
            "nativeVirtualKeyCode": 65, "modifiers": 2,
        }, timeout=10)
        send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchKeyEvent", {
            "type": "keyUp", "key": "a", "code": "KeyA", "windowsVirtualKeyCode": 65,
            "nativeVirtualKeyCode": 65, "modifiers": 2,
        }, timeout=10)
        send_chrome_command(page["webSocketDebuggerUrl"], "Input.insertText", {"text": keyword}, timeout=10)
        time.sleep(0.3)
        for etype in ("keyDown", "keyUp"):
            send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchKeyEvent", {
                "type": etype, "key": "Enter", "code": "Enter",
                "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13,
            }, timeout=10)
            time.sleep(0.1)

        found = None
        deadline = time.time() + 25
        while time.time() < deadline:
            state = eval_on_page(result_expr, timeout=15) or {}
            if state.get("count") and state.get("first"):
                found = state
                break
            time.sleep(1.5)
        if not found:
            app_log("warn", "cover.stock_no_result", keyword=keyword)
            continue
        candidates = found.get("candidates") or []
        if not candidates and found.get("first"):
            candidates = [found["first"]]
        last_candidates = candidates
        last_keyword = keyword
        # 候选逐张过视觉审核（涉政/海报/是否切题），选第一张过审的；
        # 全被拒就换下一个搜图词，绝不拿第一张凑数
        pick, review_note = _choose_cover_candidate(candidates, article, keyword)
        if not pick:
            app_log("info", "cover.stock_all_rejected", keyword=keyword, tried=len(candidates))
            continue
        human_chrome_click(page, pick["x"], pick["y"], risk_level)
        time.sleep(1.5)
        picked = eval_on_page(confirm_count_expr, timeout=15) or {}
        if picked.get("selected"):
            return {"ok": True, "keyword": keyword, "imgCount": found.get("count"),
                    "review": review_note, "src": str(pick.get("src") or "")[:120],
                    "confirm": picked.get("text")}
        app_log("warn", "cover.stock_pick_not_selected", keyword=keyword)
    if last_candidates:
        # 所有搜图词的候选都被审核拒了：保底用最后一次搜索的第一张（旧行为），
        # 绝不能让发布因为没有封面卡死；留日志方便观察审核是否过严
        app_log("warn", "cover.stock_fallback_first_unreviewed", keyword=last_keyword)
        first = last_candidates[0]
        human_chrome_click(page, first["x"], first["y"], risk_level)
        time.sleep(1.5)
        picked = eval_on_page(confirm_count_expr, timeout=15) or {}
        if picked.get("selected"):
            return {"ok": True, "keyword": last_keyword, "imgCount": len(last_candidates),
                    "review": "fallback_first_unreviewed", "src": str(first.get("src") or "")[:120],
                    "confirm": picked.get("text")}
    return {"ok": False, "reason": "图库搜了 %s 都没能选中图片" % "/".join(keywords)}


def select_baijiahao_ai_cover_image(article, risk_level="balanced"):
    """
    给百家号图文选封面。

    顺序:
        滚到下方 -> 点「选择封面」-> 先进「免费正版图库」按文章关键词搜，搜到就选第一张；
        搜不到再退回「AI封图」tab 走一键生成 -> 最后统一点右下角「确定」。

    说明:
        图库优先是刻意的：这个账号的「AI一键生成封面」实测点了不发请求（按钮常是灰的），
        当主路只会白等一两分钟。

    参数:
        article: dict，包含 title/content。
        risk_level: 风控等级。

    返回值:
        dict，包含每一步结果；ready.via 标明封面最终来自 stock_library 还是 ai。

    异常:
        RuntimeError: 图库和 AI 都拿不到封面，或确定按钮点不动时抛出。
    """
    page = get_target_chrome_page("baijiahao.baidu.com")
    prompt = " ".join(_article_cover_keywords(article)[:5]).strip() or (article.get("title") or "")[:20]
    steps = []

    def eval_on_page(expression, timeout=30):
        result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": True,
        }, timeout=timeout)
        return result.get("result", {}).get("result", {}).get("value")

    def cover_modal_state():
        return eval_on_page("""
        (() => {
          const visible = el => {
            if (!el) return false;
            const r = el.getBoundingClientRect();
            const s = getComputedStyle(el);
            return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
          };
          const textOf = el => String((el.innerText || el.textContent || el.value || el.placeholder || el.title || el.getAttribute('aria-label') || '') || '').trim().replace(/\\s+/g, ' ');
          const dialogs = Array.from(document.querySelectorAll('[role="dialog"],.cheetah-modal,.ant-modal,[class*="modal"]'))
            .filter(visible)
            .map(el => {
              const r = el.getBoundingClientRect();
              const text = textOf(el);
              return {text, left:Math.round(r.left), top:Math.round(r.top), w:Math.round(r.width), h:Math.round(r.height), cls:String(el.className || '').slice(0, 100)};
            })
            .filter(item => /正文\\/本地上传|AI封图|免费正版图库|封面预览/.test(item.text));
          const hit = dialogs.sort((a,b) => b.w * b.h - a.w * a.h)[0];
          return hit ? {open:true, text:hit.text.slice(0, 220), left:hit.left, top:hit.top, w:hit.w, h:hit.h, cls:hit.cls} : {open:false};
        })()
        """, timeout=10) or {"open": False}

    locate_cover_expr = """
    (async () => {
      const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label') || '') || '').trim().replace(/\\s+/g, ' ');
      const scrollDown = async () => {
        try { window.dispatchEvent(new WheelEvent('wheel', {deltaY: 950, bubbles:true, cancelable:true})); } catch (_) {}
        try { window.scrollBy(0, 950); } catch (_) {}
        const scrollers = Array.from(document.querySelectorAll('main,section,article,div')).filter(el => {
          try {
            const s = getComputedStyle(el);
            return /(auto|scroll)/.test(s.overflowY) && el.scrollHeight > el.clientHeight + 120;
          } catch (_) { return false; }
        }).sort((a,b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight));
        scrollers.slice(0, 5).forEach(el => {
          try { el.scrollTop = Math.min(el.scrollHeight, el.scrollTop + 950); } catch (_) {}
        });
        await sleep(360);
      };
      for (let pass = 0; pass < 10; pass++) {
        const nodes = Array.from(document.querySelectorAll('button,a,span,div,section,li,[role="button"]'));
        const clickableCover = el => {
          let cur = el;
          for (let i = 0; cur && i < 7; i++, cur = cur.parentElement) {
            if (!visible(cur)) continue;
            const r = cur.getBoundingClientRect();
            const t = textOf(cur);
            const s = getComputedStyle(cur);
            const cls = String(cur.className || '');
            if (!/选择封面/.test(t)) continue;
            if (
              (s.cursor === 'pointer' || /content|default|item/i.test(cls))
              && r.width >= 90 && r.width <= 260
              && r.height >= 70 && r.height <= 190
            ) return cur;
          }
          return null;
        };
        const hits = nodes.map(el => {
          if (!visible(el)) return null;
          const t = textOf(el);
          const desc = [t, el.id || '', String(el.className || ''), el.getAttribute('aria-label') || '', el.getAttribute('title') || ''].join(' ');
          const clickable = /选择封面/.test(desc) ? (clickableCover(el) || el) : el;
          const r = clickable.getBoundingClientRect();
          const ct = textOf(clickable);
          const cdesc = [ct, clickable.id || '', String(clickable.className || ''), clickable.getAttribute('aria-label') || '', clickable.getAttribute('title') || ''].join(' ');
          const cursor = getComputedStyle(clickable).cursor;
          let score = 0;
          if (/选择封面图片|选择封面|添加封面|封面图片|设置封面|更换封面/.test(cdesc)) score += 120;
          if (/^选择封面$/.test(ct)) score += 80;
          if (/封面/.test(cdesc)) score += 40;
          if (/图片/.test(cdesc)) score += 20;
          if (cursor === 'pointer') score += 85;
          if (/content|default|item/i.test(String(clickable.className || ''))) score += 45;
          if (r.width >= 120 && r.width <= 230 && r.height >= 90 && r.height <= 170) score += 90;
          if (/单图|三图|发布|保存|创作声明|服务协议|AI助手/.test(ct)) score -= 140;
          if (/优质封面|查看封面展示页面/.test(ct)) score -= 160;
          if (r.width > 280) score -= 90;
          if (r.top > 120 && r.top < window.innerHeight - 40) score += 35;
          if (r.width >= 70 && r.height >= 24) score += 15;
          if (ct.length > 40) score -= 30;
          return {
            el: clickable,
            text: ct.slice(0,60),
            originalText: t.slice(0,60),
            score,
            cursor,
            cls: String(clickable.className || '').slice(0, 80),
            x:r.left+r.width/2,
            y:r.top+r.height/2,
            top:Math.round(r.top),
            left:Math.round(r.left),
            w:Math.round(r.width),
            h:Math.round(r.height),
            pass
          };
        }).filter(Boolean).sort((a,b) => b.score - a.score || b.top - a.top);
        const hit = hits.find(v => v.score >= 140);
        if (hit) {
          try { hit.el.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
          await sleep(150);
          // 封面卡片在页面下方，底部那条固定操作栏（存草稿/预览/发布）会盖在它上面。
          // 只按矩形中心点算坐标，鼠标就点在操作栏上，弹窗当然不开——
          // 所以这里必须做命中测试，挑一个「点下去真的落在封面卡片上」的点。
          const pickPoint = el => {
            const r = el.getBoundingClientRect();
            for (const fy of [0.5, 0.35, 0.2, 0.65]) {
              for (const fx of [0.5, 0.3, 0.7]) {
                const x = r.left + r.width * fx;
                const y = r.top + r.height * fy;
                if (x < 4 || y < 4 || x > window.innerWidth - 4 || y > window.innerHeight - 4) continue;
                const topEl = document.elementFromPoint(x, y);
                if (topEl && (el.contains(topEl) || topEl.contains(el))) return {x, y};
              }
            }
            return null;
          };
          let point = pickPoint(hit.el);
          for (let tries = 0; !point && tries < 5; tries++) {
            try { window.scrollBy(0, 180); } catch (_) {}
            await sleep(260);
            point = pickPoint(hit.el);
          }
          const r2 = hit.el.getBoundingClientRect();
          let jsClicked = false;
          if (!point) {
            // 实在挑不出没被遮住的点，就直接在元素上派发鼠标事件兜底
            try {
              ['mousedown','mouseup','click'].forEach(type => {
                hit.el.dispatchEvent(new MouseEvent(type, {bubbles:true, cancelable:true, view:window, button:0}));
              });
              jsClicked = true;
            } catch (_) {}
          }
          return {text:hit.text, originalText:hit.originalText, score:hit.score, cursor:hit.cursor, cls:hit.cls,
                  x:(point ? point.x : r2.left+r2.width/2), y:(point ? point.y : r2.top+r2.height/2),
                  hitTested: !!point, jsClicked,
                  top:Math.round(r2.top), left:Math.round(r2.left), w:Math.round(r2.width), h:Math.round(r2.height), pass};
        }
        await scrollDown();
      }
      return null;
    })()
    """
    cover_entry = None
    modal_state = cover_modal_state()
    if modal_state.get("open"):
        steps.append({"action": "cover_modal_already_open", "state": modal_state})
    else:
        cover_entry = eval_on_page(locate_cover_expr, timeout=45)
        if not cover_entry:
            raise RuntimeError("未找到百家号底部“选择封面图片”入口")
        steps.append({"action": "locate_cover_entry", "hit": cover_entry})
        if not cover_entry.get("jsClicked"):
            click_result = human_chrome_click(page, cover_entry["x"], cover_entry["y"], risk_level)
            cover_entry.update(click_result)
        human_pause(risk_level, "step_pause")
        modal_state = {}
        deadline = time.time() + 8
        while time.time() < deadline:
            modal_state = cover_modal_state()
            if modal_state.get("open"):
                break
            time.sleep(0.4)
        steps.append({"action": "cover_modal_opened", "state": modal_state})
        if not modal_state.get("open"):
            # 真鼠标那一下没生效（被遮挡/坐标漂移），再用元素上派发事件兜底一次
            js_click = eval_on_page("""
            (() => {
              const textOf = el => String((el.innerText || el.textContent || '') || '').trim().replace(/\\s+/g, ' ');
              const el = Array.from(document.querySelectorAll('div,span,button,section,li'))
                .filter(e => /^选择封面$/.test(textOf(e)))
                .filter(e => getComputedStyle(e).cursor === 'pointer')
                .pop();
              if (!el) return {ok: false};
              ['mousedown','mouseup','click'].forEach(type => {
                el.dispatchEvent(new MouseEvent(type, {bubbles:true, cancelable:true, view:window, button:0}));
              });
              return {ok: true, cls: String(el.className || '').slice(0, 80)};
            })()
            """, timeout=15) or {"ok": False}
            steps.append({"action": "cover_entry_js_click", "state": js_click})
            deadline = time.time() + 8
            while time.time() < deadline:
                modal_state = cover_modal_state()
                if modal_state.get("open"):
                    break
                time.sleep(0.4)
        if not modal_state.get("open"):
            raise RuntimeError("点击“选择封面”后未打开封面窗口: " + json.dumps({"cover_entry": cover_entry, "modal": modal_state}, ensure_ascii=False)[:600])

    # 封面来源顺序：正文插图优先（已过审、最相关）-> 免费正版图库（候选逐张过视觉审核）
    # -> AI 封图兜底。正文插图在插入前都过了视觉审核，拿它当封面相关性最有保障。
    body = {"ok": False, "reason": "未执行"}
    try:
        body = _pick_baijiahao_body_cover(page, article, risk_level, eval_on_page)
    except Exception as exc:
        body = {"ok": False, "reason": str(exc)[:200]}
    steps.append({"action": "body_cover_first", "state": body})
    if body.get("ok"):
        cover_via = "body_image"
        app_log("info", "cover.body_first_ok", src=body.get("src", "")[:80])
    else:
        if not str(body.get("reason") or "").startswith("未执行"):
            app_log("info", "cover.body_first_failed", reason=body.get("reason"))
        # 这个账号的「AI一键生成封面」实测点了不发请求（按钮常是灰的），拿它当主路只会白等，
        # 所以图库优先、AI 兜底
        stock = _pick_baijiahao_stock_cover(page, article, risk_level, eval_on_page)
        steps.append({"action": "stock_cover_first", "state": stock})
        if stock.get("ok"):
            cover_via = "stock_library"
            app_log("info", "cover.stock_first_ok", keyword=stock.get("keyword"), review=stock.get("review"))
        else:
            cover_via = "ai"
            app_log("warn", "cover.stock_first_failed", state=stock)

    ai_tab_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el.innerText || el.textContent || el.value || el.placeholder || el.title || el.getAttribute('aria-label') || '') || '').trim().replace(/\\s+/g, ' ');
      const modal = Array.from(document.querySelectorAll('[role="dialog"],.cheetah-modal,.ant-modal,[class*="modal"]'))
        .filter(visible)
        .filter(el => /正文\\/本地上传|AI封图|免费正版图库|封面预览/.test(textOf(el)))
        .sort((a,b) => b.getBoundingClientRect().width * b.getBoundingClientRect().height - a.getBoundingClientRect().width * a.getBoundingClientRect().height)[0];
      const root = modal || document;
      const nodes = Array.from(root.querySelectorAll('button,a,span,div,li,[role="tab"],[role="button"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const desc = [t, el.id || '', String(el.className || ''), el.getAttribute('aria-label') || '', el.getAttribute('title') || ''].join(' ');
        let score = 0;
        if (/^AI\\s*封图$|^AI\\s*封面$|AI封图|AI封面|智能封面|智能封图/.test(desc)) score += 150;
        if (el.getAttribute('role') === 'tab') score += 25;
        if (/cheetah-tabs-tab-btn|cheetah-tabs-tab/.test(String(el.className || ''))) score += 35;
        if (r.top > 10 && r.top < Math.min(window.innerHeight - 40, 120)) score += 35;
        if (r.left > 180 && r.left < 420) score += 20;
        if (t.length > 24) score -= 40;
        return {el, text:t, score, x:r.left+r.width/2, y:r.top+Math.min(Math.max(r.height / 2, 8), 18), top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height), cls:String(el.className || '').slice(0,80)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || a.top - b.top);
      const hit = hits.find(v => v.score >= 100);
      if (!hit) return null;
      try { hit.el.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      const r2 = hit.el.getBoundingClientRect();
      return {text:hit.text, score:hit.score, x:r2.left+r2.width/2, y:r2.top+Math.min(Math.max(r2.height / 2, 8), 18), top:Math.round(r2.top), left:Math.round(r2.left), w:Math.round(r2.width), h:Math.round(r2.height), cls:hit.cls};
    })()
    """
    ai_tab = None
    if cover_via == "ai":
        for _ in range(10):
            ai_tab = eval_on_page(ai_tab_expr, timeout=20)
            if ai_tab:
                break
            time.sleep(0.6)
        if not ai_tab:
            raise RuntimeError("已打开封面窗口，图库没搜到图，也没找到“AI封图”tab")
        steps.append({"action": "locate_ai_cover_tab", "hit": ai_tab})
        click_result = human_chrome_click(page, ai_tab["x"], ai_tab["y"], risk_level)
        ai_tab.update(click_result)
        human_pause(risk_level, "step_pause")

    smart_cover_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el.innerText || el.textContent || el.value || el.placeholder || el.title || el.getAttribute('aria-label') || '') || '').trim().replace(/\\s+/g, ' ');
      const modal = Array.from(document.querySelectorAll('[role="dialog"],.cheetah-modal,.ant-modal,[class*="modal"]'))
        .filter(visible)
        .filter(el => /正文\\/本地上传|AI封图|免费正版图库|封面预览|根据全文智能生成封面/.test(textOf(el)))
        .sort((a,b) => b.getBoundingClientRect().width * b.getBoundingClientRect().height - a.getBoundingClientRect().width * a.getBoundingClientRect().height)[0];
      const root = modal || document;
      const nodes = Array.from(root.querySelectorAll('button,a,span,div,[role="button"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const cls = String(el.className || '');
        let score = 0;
        if (/^(根据全文智能生成封面|AI一键生成封面|一键生成封面)$/.test(t)) score += 220;
        else if (/根据全文智能生成封面|AI一键生成封面|一键生成封面/.test(t)) score += 150;
        if (getComputedStyle(el).cursor === 'pointer') score += 45;
        if (/theme|placeholder|button|btn/i.test(cls)) score += 20;
        if (r.top > 60 && r.top < 180 && r.left > 350 && r.left < 760) score += 35;
        if (/AI封图|正文\\/本地上传|免费正版图库|取消|确定/.test(t)) score -= 100;
        return {el, text:t, score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height), cls:cls.slice(0,80)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || a.top - b.top);
      const hit = hits.find(v => v.score >= 120);
      if (!hit) return null;
      const r2 = hit.el.getBoundingClientRect();
      return {text:hit.text, score:hit.score, x:r2.left+r2.width/2, y:r2.top+r2.height/2, top:Math.round(r2.top), left:Math.round(r2.left), w:Math.round(r2.width), h:Math.round(r2.height), cls:hit.cls};
    })()
    """
    smart_cover = None
    if cover_via == "ai":
        for _ in range(10):
            smart_cover = eval_on_page(smart_cover_expr, timeout=20)
            if smart_cover:
                break
            time.sleep(0.5)
        if smart_cover:
            steps.append({"action": "locate_smart_cover_button", "hit": smart_cover})
            click_result = human_chrome_click(page, smart_cover["x"], smart_cover["y"], risk_level)
            smart_cover.update(click_result)
            human_pause(risk_level, "step_pause")
        else:
            app_log("warn", "cover.smart_cover_missing")

    prompt_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const textOf = el => String((el.innerText || el.textContent || el.value || el.placeholder || el.title || el.getAttribute('aria-label') || '') || '').trim().replace(/\\s+/g, ' ');
      const clearText = el => {
        if (!el) return false;
        el.focus();
        if (/^(INPUT|TEXTAREA)$/.test(el.tagName)) {
          const proto = Object.getPrototypeOf(el);
          const setter = Object.getOwnPropertyDescriptor(proto, 'value') && Object.getOwnPropertyDescriptor(proto, 'value').set;
          if (setter) setter.call(el, ''); else el.value = '';
        } else if (el.isContentEditable) {
          el.innerHTML = '';
          el.innerText = '';
        } else {
          el.textContent = '';
        }
        try { el.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'deleteContentBackward', data:null})); } catch (_) {}
        try { el.dispatchEvent(new Event('input', {bubbles:true})); } catch (_) {}
        try { el.dispatchEvent(new Event('change', {bubbles:true})); } catch (_) {}
        return true;
      };
      const modal = Array.from(document.querySelectorAll('[role="dialog"],.cheetah-modal,.ant-modal,[class*="modal"]'))
        .filter(visible)
        .filter(el => /正文\\/本地上传|AI封图|免费正版图库|封面预览|图片生成/.test(textOf(el)))
        .sort((a,b) => b.getBoundingClientRect().width * b.getBoundingClientRect().height - a.getBoundingClientRect().width * a.getBoundingClientRect().height)[0];
      const root = modal || document;
      const nodes = Array.from(root.querySelectorAll('textarea,input,[contenteditable="true"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const parentText = String((el.parentElement && (el.parentElement.innerText || el.parentElement.textContent)) || '').slice(0, 120);
        const desc = [el.id || '', String(el.className || ''), el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || '', String(el.innerText || el.textContent || '').slice(0, 50), parentText].join(' ');
        let score = 0;
        if (/关键词|描述|主题|提示词|图片生成|画面描述|图片要素|封图|封面|请输入|想要|prompt/i.test(desc)) score += 100;
        if (r.width > 200 && r.height > 28) score += 35;
        if (r.top > 60 && r.top < window.innerHeight - 80) score += 20;
        if (r.left < window.innerWidth * 0.72) score += 20;
        if (/搜索|标题|正文|content|title/i.test(desc)) score -= 90;
        return {el, score, x:r.left+Math.min(80, Math.max(30, r.width/4)), y:r.top+Math.min(18, Math.max(10, r.height/2)), top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height), desc:desc.slice(0,100)};
      }).filter(Boolean).sort((a,b) => b.score - a.score);
      const hit = hits.find(v => v.score >= 80);
      if (!hit) return null;
      clearText(hit.el);
      return {score:hit.score, x:hit.x, y:hit.y, top:hit.top, left:hit.left, w:hit.w, h:hit.h, desc:hit.desc};
    })()
    """
    prompt_box = eval_on_page(prompt_expr, timeout=20) if cover_via == "ai" else None
    if prompt_box and not smart_cover:
        steps.append({"action": "locate_ai_cover_prompt", "hit": prompt_box, "prompt": prompt})
        human_chrome_click(page, prompt_box["x"], prompt_box["y"], risk_level)
        human_insert_text(page, prompt, risk_level)
        human_pause(risk_level, "hover_pause")
    elif cover_via == "ai":
        app_log("warn", "cover.ai_prompt_missing", prompt=prompt)

    generate_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el.innerText || el.textContent || el.value || el.placeholder || el.title || el.getAttribute('aria-label') || '') || '').trim().replace(/\\s+/g, ' ');
      const colorScore = value => {
        const nums = String(value || '').match(/\\d+(?:\\.\\d+)?/g) || [];
        const rgb = nums.slice(0, 3).map(Number);
        if (rgb.length < 3) return 0;
        const [r, g, b] = rgb;
        return (g > 110 && g > r * 1.08 && g > b * 1.08) ? 40 : 0;
      };
      const modal = Array.from(document.querySelectorAll('[role="dialog"],.cheetah-modal,.ant-modal,[class*="modal"]'))
        .filter(visible)
        .filter(el => /正文\\/本地上传|AI封图|免费正版图库|封面预览|一键智能生图|生成AI图片/.test(textOf(el)))
        .sort((a,b) => b.getBoundingClientRect().width * b.getBoundingClientRect().height - a.getBoundingClientRect().width * a.getBoundingClientRect().height)[0];
      const root = modal || document;
      const nodes = Array.from(root.querySelectorAll('button,a,span,div,svg,path,[role="button"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const s = getComputedStyle(el);
        const cls = String(el.className || '');
        const parentText = String((el.parentElement && (el.parentElement.innerText || el.parentElement.textContent)) || '').trim().replace(/\\s+/g, ' ');
        let score = colorScore(s.backgroundColor);
        if (/一键生成|立即生成|开始生成|生成封面|生成封图|一键智能生图|生成AI图片|^生成$/.test(t)) score += 140;
        if (/一键生成|立即生成|开始生成|生成封面|生成封图|一键智能生图|生成AI图片|^生成$/.test(parentText)) score += 80;
        if (/btn|button|send|submit|generate|create/i.test(cls)) score += 45;
        if (r.width >= 22 && r.width <= 44 && r.height >= 22 && r.height <= 44 && r.left > 720 && r.left < 840 && r.top > 110 && r.top < 180) score += 160;
        if (/取消|关闭|返回|确定|保存/.test(t)) score -= 100;
        if (r.left > window.innerWidth * 0.45) score += 35;
        if (r.top > 70 && r.top < 220) score += 35;
        if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'button') score += 20;
        return {el, text:t || parentText.slice(0,80), score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height), cls:cls.slice(0,80)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || b.left - a.left);
      const hit = hits.find(v => v.score >= 100);
      if (!hit) return null;
      const r2 = hit.el.getBoundingClientRect();
      return {text:hit.text, score:hit.score, x:r2.left+r2.width/2, y:r2.top+r2.height/2, top:Math.round(r2.top), left:Math.round(r2.left), w:Math.round(r2.width), h:Math.round(r2.height), cls:hit.cls};
    })()
    """
    generate_button = eval_on_page(generate_expr, timeout=20) if cover_via == "ai" else None
    if cover_via == "ai":
        if not generate_button:
            raise RuntimeError("未找到 AI封图右侧“一键生成”按钮")
        steps.append({"action": "locate_ai_generate_button", "hit": generate_button})
        click_result = human_chrome_click(page, generate_button["x"], generate_button["y"], risk_level)
        generate_button.update(click_result)
        human_pause(risk_level, "step_pause")

    ready_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.placeholder || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const disabled = el => {
        if (!el) return true;
        const s = getComputedStyle(el);
        const cls = String(el.className || '');
        return !!el.disabled ||
          el.getAttribute('disabled') !== null ||
          el.getAttribute('aria-disabled') === 'true' ||
          s.cursor === 'not-allowed' ||
          s.pointerEvents === 'none' ||
          /disabled|is-disabled/.test(cls);
      };
      const modal = Array.from(document.querySelectorAll('[role="dialog"],.cheetah-modal,.ant-modal,[class*="modal"]'))
        .filter(visible)
        .filter(el => /正文\\/本地上传|AI封图|免费正版图库|封面预览|根据全文智能生成封面|一键智能生图|生成AI图片/.test(textOf(el)))
        .sort((a,b) => b.getBoundingClientRect().width * b.getBoundingClientRect().height - a.getBoundingClientRect().width * a.getBoundingClientRect().height)[0];
      const root = modal || document;
      const mr = modal ? modal.getBoundingClientRect() : {left:0, top:0, right:window.innerWidth, bottom:window.innerHeight, width:window.innerWidth, height:window.innerHeight};
      const text = textOf(root);
      const percentMatches = Array.from(text.matchAll(/(\\d{1,3})\\s*%/g)).map(m => parseInt(m[1], 10)).filter(n => !Number.isNaN(n));
      const maxPercent = percentMatches.length ? Math.max(...percentMatches) : 0;
      const media = Array.from(root.querySelectorAll('img,canvas,[style*="background-image"]')).map(el => {
        if (!visible(el)) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        const bg = String(s.backgroundImage || '');
        const hasImage = el.tagName === 'IMG' || el.tagName === 'CANVAS' || (bg && bg !== 'none' && /url\\(/.test(bg));
        if (!hasImage) return null;
        return {left:r.left, top:r.top, w:r.width, h:r.height, tag:el.tagName};
      }).filter(Boolean).filter(item => {
        const inLeftResultArea =
          item.left >= mr.left + 12 &&
          item.left < mr.left + mr.width * 0.72 &&
          item.top >= mr.top + 110 &&
          item.top < mr.bottom - 62;
        return inLeftResultArea && item.w >= 100 && item.h >= 66;
      });
      const generating = /生成中|正在生成|排队|请稍候|加载中/.test(text) && maxPercent < 100;
      const readyText = /生成完成|重新生成|换一张|更换|已生成|下载|使用/.test(text);
      const confirmClickable = Array.from(root.querySelectorAll('button,[role="button"],a,span,div')).some(el => {
        if (!visible(el)) return false;
        const r = el.getBoundingClientRect();
        return /^确定(?:\\s*\\(\\d+\\))?$/.test(textOf(el)) &&
          r.left > mr.left + mr.width * 0.68 &&
          r.top > mr.top + mr.height * 0.76 &&
          !disabled(el);
      });
      const ready = maxPercent >= 100 || (media.length > 0 && !generating && (readyText || confirmClickable));
      return {
        ready,
        maxPercent,
        leftResultImages: media.length,
        generating,
        confirmClickable,
        media: media.slice(0, 4).map(item => ({left:Math.round(item.left), top:Math.round(item.top), w:Math.round(item.w), h:Math.round(item.h), tag:item.tag})),
        preview:text.slice(-500)
      };
    })()
    """
    ready = None
    if cover_via == "stock_library":
        ready = {"ready": True, "via": "stock_library", "keyword": stock.get("keyword")}
    else:
        started = time.time()
        deadline = started + 180
        while time.time() < deadline:
            ready = eval_on_page(ready_expr, timeout=20) or {}
            if ready.get("ready"):
                break
            # 20 秒还没有任何生成迹象（没进度、没转圈），就别干等 180 秒了
            if time.time() - started > 20 and not ready.get("generating") and not ready.get("maxPercent"):
                break
            time.sleep(3.0)
        if not ready or not ready.get("ready"):
            app_log("warn", "cover.ai_generate_dead", state=ready or {})
            steps.append({"action": "ai_generate_no_response", "state": ready or {}})
            raise RuntimeError("图库没搜到图，AI封图也没反应: " + json.dumps({"stock": stock, "ai": ready or {}}, ensure_ascii=False)[:500])
        ready["via"] = "ai"
    steps.append({"action": "ai_cover_ready", "state": ready})

    confirm_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const disabled = el => {
        if (!el) return true;
        const s = getComputedStyle(el);
        const cls = String(el.className || '');
        return !!el.disabled ||
          el.getAttribute('disabled') !== null ||
          el.getAttribute('aria-disabled') === 'true' ||
          s.cursor === 'not-allowed' ||
          s.pointerEvents === 'none' ||
          /disabled|is-disabled/.test(cls);
      };
      const buttonLike = el => {
        let cur = el;
        for (let i = 0; cur && i < 6; i++, cur = cur.parentElement) {
          if (!visible(cur)) continue;
          if (cur.tagName === 'BUTTON' || cur.getAttribute('role') === 'button' || getComputedStyle(cur).cursor === 'pointer') return cur;
        }
        return el;
      };
      const modal = Array.from(document.querySelectorAll('[role="dialog"],.cheetah-modal,.ant-modal,[class*="modal"]'))
        .filter(visible)
        .filter(el => /正文\\/本地上传|AI封图|免费正版图库|封面预览|根据全文智能生成封面|一键智能生图|生成AI图片/.test(textOf(el)))
        .sort((a,b) => b.getBoundingClientRect().width * b.getBoundingClientRect().height - a.getBoundingClientRect().width * a.getBoundingClientRect().height)[0];
      const root = modal || document;
      const mr = modal ? modal.getBoundingClientRect() : {left:0, top:0, width:window.innerWidth, height:window.innerHeight};
      const nodes = Array.from(root.querySelectorAll('button,a,span,div,[role="button"]'));
      const seen = new Set();
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const clickEl = buttonLike(el);
        if (!visible(clickEl) || seen.has(clickEl)) return null;
        seen.add(clickEl);
        const r = clickEl.getBoundingClientRect();
        const t = textOf(clickEl) || textOf(el);
        const isDisabled = disabled(clickEl);
        let score = 0;
        if (/^确定(?:\\s*\\(\\d+\\))?$/.test(t)) score += 260;
        else if (/^完成$|^使用$|^保存$|^应用$|确认选择/.test(t)) score += 120;
        if (/取消|关闭|返回|重新生成|一键生成|生成/.test(t)) score -= 120;
        if (r.left > mr.left + mr.width * 0.68) score += 90;
        if (r.top > mr.top + mr.height * 0.76) score += 90;
        if (clickEl.tagName === 'BUTTON' || clickEl.getAttribute('role') === 'button') score += 35;
        if (isDisabled) score -= 260;
        return {
          el: clickEl,
          text:t,
          score,
          disabled:isDisabled,
          cursor:getComputedStyle(clickEl).cursor,
          x:r.left+r.width/2,
          y:r.top+r.height/2,
          top:Math.round(r.top),
          left:Math.round(r.left),
          w:Math.round(r.width),
          h:Math.round(r.height)
        };
      }).filter(Boolean).sort((a,b) => b.score - a.score || b.left - a.left);
      const hit = hits.find(v => v.score >= 220 && !v.disabled);
      if (!hit) {
        return {
          ready:false,
          candidates:hits.slice(0, 5).map(v => ({text:v.text, score:v.score, disabled:v.disabled, cursor:v.cursor, left:v.left, top:v.top, w:v.w, h:v.h}))
        };
      }
      const r2 = hit.el.getBoundingClientRect();
      return {ready:true, text:hit.text, score:hit.score, disabled:false, x:r2.left+r2.width/2, y:r2.top+r2.height/2, top:Math.round(r2.top), left:Math.round(r2.left), w:Math.round(r2.width), h:Math.round(r2.height)};
    })()
    """
    confirm = None
    confirm_state = None
    for _ in range(60):
        confirm_state = eval_on_page(confirm_expr, timeout=20)
        if confirm_state and confirm_state.get("ready"):
            confirm = confirm_state
            break
        time.sleep(1.0)
    if not confirm:
        raise RuntimeError("AI封图生成后未找到可点击的右下角“确定”按钮，最后状态: " + json.dumps(confirm_state or {}, ensure_ascii=False)[:600])
    steps.append({"action": "locate_confirm_button", "hit": confirm})
    click_result = human_chrome_click(page, confirm["x"], confirm["y"], risk_level)
    confirm.update(click_result)

    close_expr = """
    (() => {
      const text = String(document.body && (document.body.innerText || document.body.textContent) || '');
      const hasDialog = Array.from(document.querySelectorAll('[role="dialog"],.ant-modal,.cheetah-modal,.cheetah-drawer,.ant-drawer')).some(el => {
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      });
      return {closed: !hasDialog || !/AI封图|AI封面|一键生成/.test(text), hasDialog, preview:text.slice(-300)};
    })()
    """
    close_state = {}
    for _ in range(20):
        close_state = eval_on_page(close_expr, timeout=10) or {}
        if close_state.get("closed"):
            break
        time.sleep(0.6)
    steps.append({"action": "cover_window_closed", "state": close_state})
    if not close_state.get("closed"):
        raise RuntimeError("点击确定后封面窗口未关闭")

    return {
        "ok": True,
        "prompt": prompt,
        "steps": steps,
        "cover_entry": cover_entry,
        "ai_tab": ai_tab,
        "generate_button": generate_button,
        "ready": ready,
        "confirm": confirm,
        "close_state": close_state,
    }


def click_baijiahao_bottom_publish_button(fast_after_cover=False):
    """
    滚动到百家号编辑页底部，并点击最终发布按钮。

    参数:
        无。

        fast_after_cover: True 时优先点击当前底部固定栏发布按钮，减少封面确认后的等待。

    返回值:
        dict，包含点击结果与限流等待信息。

    异常:
        RuntimeError: 找不到最终发布按钮时抛出。
    """
    waited = wait_for_post_rate_limit()
    page = get_target_chrome_page("baijiahao.baidu.com")
    expression = """
    (async () => {
      const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
      const visible = el => {
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const findPublish = () => {
        if (dialogOpen()) return null;
        const nodes = Array.from(document.querySelectorAll('button,a,span,div,[role="button"]'));
        const hits = nodes.map(el => {
          if (!visible(el)) return null;
          const t = String(el.innerText || el.textContent || '').trim().replace(/\s+/g, ' ');
          if (t !== '发布') return null;
          const r = el.getBoundingClientRect();
          let score = 0;
          if (r.top > window.innerHeight * 0.62) score += 70;
          else if (r.top > window.innerHeight * 0.45) score += 35;
          if (r.left > window.innerWidth * 0.62) score += 70;
          else if (r.left > window.innerWidth * 0.45) score += 35;
          if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'button') score += 25;
          if (/primary|submit|publish/i.test(String(el.className || ''))) score += 25;
          if (getComputedStyle(el).cursor === 'pointer') score += 15;
          if (r.top < window.innerHeight * 0.35 || r.left < window.innerWidth * 0.35) score -= 90;
          return {el, score, x:r.left + r.width/2, y:r.top + r.height/2, top:Math.round(r.top), left:Math.round(r.left)};
        }).filter(Boolean).sort((a,b) => b.score - a.score);
        return hits.find(v => v.score >= 60) || null;
      };
      const dialogOpen = () => Array.from(document.querySelectorAll('[role="dialog"],.ant-modal,.cheetah-modal,.cheetah-drawer,.ant-drawer')).some(el => visible(el) && /AI封图|AI封面|封面预览|一键生成/.test(String(el.innerText || el.textContent || '')));
      // 封面确认后缩略图仍在异步上传，过早点发布会静默失效（页面停留在编辑器）。
      // 上传中的转圈是 CSS spinner 而非 img 加载态，需要同时检测两类信号。
      const loadingBigImages = () => Array.from(document.images).filter(img => {
        try {
          const r = img.getBoundingClientRect();
          return r.width > 80 && r.height > 60 && !img.complete;
        } catch (e) { return false; }
      }).length;
      // 编辑页上常驻容器的 class 里也常带 spin/loading/uploading 字样（AI 助手面板、
      // 自动保存提示、图库入口…），只按 class 匹配会一直数出「还在转」，
      // 于是白等满整个上限——用户看到的就是点发布前多卡了十来秒。
      // 真正的 spinner 是小尺寸且带 CSS 动画的，按这两个条件收紧。
      const spinning = el => {
        let node = el;
        for (let i = 0; node && i < 3; i++, node = node.firstElementChild) {
          const s = getComputedStyle(node);
          const name = String(s.animationName || '');
          if (name && name !== 'none') return true;
        }
        return false;
      };
      const loadingSpinners = () => Array.from(document.querySelectorAll('.ant-spin,.cheetah-spin,[class*="spin"],[class*="loading"],[class*="uploading"]')).filter(el => {
        try {
          if (!visible(el)) return false;
          const r = el.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0) return false;
          if (r.width > 120 || r.height > 120) return false;
          return spinning(el);
        } catch (e) { return false; }
      }).length;
      const waitImagesSettled = async (maxMs) => {
        const startedAt = Date.now();
        const deadline = startedAt + maxMs;
        while (Date.now() < deadline) {
          if (loadingBigImages() === 0 && loadingSpinners() === 0) {
            return {settled: true, ms: Date.now() - startedAt, images: 0, spinners: 0};
          }
          await sleep(200);
        }
        return {settled: false, ms: Date.now() - startedAt,
                images: loadingBigImages(), spinners: loadingSpinners()};
      };
      const waitCoverGone = async (maxMs) => {
        const deadline = Date.now() + maxMs;
        while (Date.now() < deadline) {
          if (!dialogOpen()) return true;
          await sleep(80);
        }
        return !dialogOpen();
      };
      const settleWait = FAST_AFTER_COVER ? 1200 : 1800;
      const coverGone = await waitCoverGone(settleWait);
      if (FAST_AFTER_COVER) {
        // 封面缩略图通常一两秒就传完，给 8 秒上限足够；再固定稳定 2.5 秒（用户要求 2~3 秒）
        const settle = await waitImagesSettled(8000);
        await sleep(2500);
        const delayed = findPublish();
        if (delayed) {
          return {
            x: delayed.x,
            y: delayed.y,
            top: delayed.top,
            left: delayed.left,
            score: delayed.score,
            mode: 'delayed-visible',
            coverGone,
            imagesSettled: settle.settled,
            settleMs: settle.ms,
            settleLeft: {images: settle.images, spinners: settle.spinners}
          };
        }
      }
      const scrollBottom = async () => {
        const rounds = FAST_AFTER_COVER ? 3 : 9;
        const pause = FAST_AFTER_COVER ? 120 : 350;
        for (let i = 0; i < rounds; i++) {
          const hit = findPublish();
          if (hit) return hit;
          window.dispatchEvent(new WheelEvent('wheel', {deltaY: 1200, bubbles:true, cancelable:true}));
          window.scrollBy(0, 1200);
          const scrollers = Array.from(document.querySelectorAll('main,section,div')).filter(el => {
            const s = getComputedStyle(el);
            return /(auto|scroll)/.test(s.overflowY) && el.scrollHeight > el.clientHeight + 120;
          }).sort((a,b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight));
          scrollers.slice(0, 4).forEach(el => { el.scrollTop = el.scrollHeight; });
          await sleep(pause);
        }
        return findPublish();
      };
      const hit = await scrollBottom();
      if (!hit) return null;
      hit.el.scrollIntoView({block:'center', inline:'center'});
      await sleep(FAST_AFTER_COVER ? 60 : 200);
      const r = hit.el.getBoundingClientRect();
      return {x:r.left + r.width/2, y:r.top + r.height/2, top:Math.round(r.top), left:Math.round(r.left), score:hit.score, mode:'scroll-find', coverGone};
    })()
    """.replace("FAST_AFTER_COVER", "true" if fast_after_cover else "false")
    result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": expression,
        "returnByValue": True,
        "awaitPromise": True,
    }, timeout=60)
    value = result.get("result", {}).get("result", {}).get("value")
    if not value:
        raise RuntimeError("未在页面底部找到最终发布按钮")
    x = value["x"]
    y = value["y"]
    for event_type in ("mouseMoved", "mousePressed", "mouseReleased"):
        params = {"type": event_type, "x": x, "y": y, "button": "left", "clickCount": 1}
        if event_type == "mousePressed":
            params["buttons"] = 1
        send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", params)
        time.sleep(0.08)
    return {"ok": True, "title": page.get("title"), "url": page.get("url"), "x": x, "y": y,
            "waited_seconds": waited, "qps_limit": POST_QPS_LIMIT, "mode": value.get("mode"),
            "cover_gone": value.get("coverGone"),
            # 封面确认后到底等了多久、还有哪些加载信号没消，用来盯「点发布前卡太久」
            "settle_ms": value.get("settleMs"), "settle_left": value.get("settleLeft")}


def _bjh_eval_value(page, expression, timeout=30, await_promise=False):
    """
    在百家号页面执行 JS 并取出返回值，句柄失效时由 run_on_baijiahao_editor_page 内部重试。

    参数:
        page: 页面句柄。
        expression: JS 表达式。

    返回值:
        JS 求值结果（通常为 dict），失败时返回 None。
    """
    result = run_on_baijiahao_editor_page(page, expression, timeout=timeout, await_promise=await_promise) or {}
    value = (result.get("result") or {}).get("result") or {}
    value = value.get("value") if isinstance(value, dict) else None
    return value


def _bjh_set_file_input(page, selector, file_path, timeout=30):
    """
    通过 CDP DOM.setFileInputFiles 给隐藏的 input[type=file] 赋本地文件，
    等价于用户在文件选择框里选中该文件，会触发平台的真实上传流程。

    三步命令必须跑在同一条连接上：nodeId 是会话级标识，跳连接会失效。

    参数:
        page: 页面句柄。
        selector: file input 的 CSS 选择器。
        file_path: 本地图片绝对路径。

    返回值:
        dict，包含 ok 与失败原因。
    """
    ws = page["webSocketDebuggerUrl"]
    abs_path = os.path.abspath(file_path)

    def query_call(prev):
        root = ((prev[0].get("result") or {}).get("root") or {}).get("nodeId")
        return ("DOM.querySelector", {"nodeId": root or 0, "selector": selector})

    def set_file_call(prev):
        node_id = (prev[1].get("result") or {}).get("nodeId")
        return ("DOM.setFileInputFiles", {"files": [abs_path], "nodeId": node_id or 0})

    try:
        responses = send_chrome_commands(ws, [
            ("DOM.getDocument", {"depth": -1, "pierce": True}),
            query_call,
            set_file_call,
        ], timeout=timeout, raise_on_error=False)
    except RuntimeError as exc:
        return {"ok": False, "reason": str(exc)[:200]}
    if len(responses) < 3:
        return {"ok": False, "reason": "cdp_sequence_incomplete"}
    root = ((responses[0].get("result") or {}).get("root") or {}).get("nodeId")
    if not root:
        return {"ok": False, "reason": "dom_root_unavailable"}
    node_id = (responses[1].get("result") or {}).get("nodeId")
    if not node_id:
        return {"ok": False, "reason": "file_input_not_found: " + selector}
    if responses[2].get("error"):
        return {"ok": False,
                "reason": "set_file_failed: " + json.dumps(responses[2]["error"], ensure_ascii=False)[:200]}
    return {"ok": True, "node_id": node_id}


_BJH_IMAGE_DIALOG_EXPR = """
(() => {
  const visible = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const modal = Array.from(document.querySelectorAll('.cheetah-modal-content')).filter(visible)[0];
  const fileInput = Array.from(document.querySelectorAll('input[type="file"]'))
    .filter(el => /image/.test(el.accept || ''))[0];
  const text = modal ? String(modal.innerText || '').replace(/\\s+/g, ' ') : '';
  let confirm = null;
  let confirmDisabled = false;
  if (modal) {
    const btns = Array.from(modal.querySelectorAll('button')).filter(visible).map(el => {
      const r = el.getBoundingClientRect();
      return {t: String(el.innerText || '').trim(), x: r.left + r.width / 2, y: r.top + r.height / 2,
              disabled: !!(el.disabled || el.getAttribute('aria-disabled') === 'true' ||
                           /disabled/.test(String(el.className || '')))};
    }).filter(b => /^(确认|确定)(\s*\(\d+\))?$/.test(b.t));
    const enabled = btns.filter(b => !b.disabled)[0];
    confirm = enabled || null;
    confirmDisabled = !enabled && btns.length > 0;
  }
  return {
    open: !!modal,
    text: text.slice(0, 160),
    hasFileInput: !!fileInput,
    uploaded: /上传成功/.test(text),
    failed: /(上传失败|失败)/.test(text),
    confirm: confirm,
    confirmDisabled: confirmDisabled
  };
})()
"""


def insert_baijiahao_body_material_images(page, article, risk_level="balanced"):
    """
    把文章绑定的素材作为正文插图上传进百家号 UEditor，不影响封面选择流程。

    必须走编辑器自带的「图片 → 本地上传」流程：平台会把本地文件上传到自己的
    图床并生成 p.bjh-image-container 图片块；若直接把 data URL 注入正文，保存/发布时
    会被过滤掉（线上文章看不到插图）。图片来源仅限素材库已落盘的本地文件。

    参数:
        page: 百家号编辑页句柄。
        article: dict，包含 body_materials（由 attach_body_materials_to_article 绑定）。
        risk_level: 拟人化等级，仅用于点击节流。

    返回值:
        dict，包含 ok、inserted、expected、details 等信息。
    """
    materials = article.get("body_materials") or []
    if not materials:
        return {"ok": True, "skipped": True, "reason": "no_body_materials", "count": 0}
    # 本文件由 server.py 加载进共享命名空间，materials 模块的路径工具直接可用
    to_abs_path = globals().get("_material_abs_path")
    if not callable(to_abs_path):
        return {"ok": False, "skipped": True, "reason": "materials_module_unavailable", "count": 0}
    images = []
    for asset in materials[:3]:
        try:
            path = to_abs_path(asset.get("local_path") or "")
            if path and os.path.exists(path):
                images.append({"id": asset.get("id"), "path": path})
            else:
                app_log("warn", "baijiahao.body_material_missing", asset_id=asset.get("id"), path=path)
        except Exception as exc:
            app_log("warn", "baijiahao.body_material_prepare_failed", asset_id=asset.get("id"), error=str(exc))
    if not images:
        return {"ok": False, "skipped": True, "reason": "no_readable_body_materials", "count": 0}

    total = len(images)
    inserted = 0
    details = []
    for idx, image in enumerate(images):
        detail = {"id": image.get("id"), "index": idx}
        try:
            # 1) 定位插入点：按当前段落均匀分布，跳过已是图片块的段落
            caret_expr = """
            (() => {
              const IDX = __IDX__, TOTAL = __TOTAL__;
              const visible = el => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
              };
              const frame = Array.from(document.querySelectorAll('iframe')).filter(f => {
                try {
                  if (!visible(f)) return false;
                  const d = f.contentDocument;
                  return !!(d && d.body && d.body.querySelectorAll('p').length);
                } catch (e) { return false; }
              }).sort((a, b) => {
                const ar = a.getBoundingClientRect(), br = b.getBoundingClientRect();
                return (br.width * br.height) - (ar.width * ar.height);
              })[0];
              if (!frame) return {ok: false, reason: 'editor_iframe_not_found'};
              const doc = frame.contentDocument;
              const paras = Array.from(doc.body.querySelectorAll('p')).filter(p =>
                String(p.textContent || '').trim() && !p.querySelector('img'));
              if (!paras.length) return {ok: false, reason: 'no_text_paragraphs', iframe: frame.id};
              const point = Math.min(paras.length - 1, Math.max(0, Math.floor(paras.length * (IDX + 1) / (TOTAL + 1))));
              const target = paras[point];
              target.scrollIntoView({block: 'center'});
              const fr = frame.getBoundingClientRect();
              // 取段落最后一行的右端作为点击点，等价于真人把光标停在段末
              const rects = Array.from(target.getClientRects()).filter(r => r.width > 0 && r.height > 0);
              const last = rects[rects.length - 1] || target.getBoundingClientRect();
              return {
                ok: true, point: point, paragraphs: paras.length, iframe: frame.id,
                x: Math.round(fr.left + Math.min(last.right + 2, fr.width - 4)),
                y: Math.round(fr.top + (last.top + last.bottom) / 2),
                imgCountBefore: doc.body.querySelectorAll('img').length
              };
            })()
            """.replace("__IDX__", str(idx)).replace("__TOTAL__", str(total))
            caret = _bjh_eval_value(page, caret_expr, timeout=30) or {}
            if not caret.get("ok"):
                detail["stage"] = "caret"
                detail["reason"] = caret.get("reason") or "caret_failed"
                details.append(detail)
                continue
            detail["point"] = caret.get("point")
            detail["paragraphs"] = caret.get("paragraphs")
            before_imgs = caret.get("imgCountBefore") or 0
            # 2) 真人点击段落末尾，让 UEditor 记录光标位置
            human_chrome_click(page, caret["x"], caret["y"], risk_level)
            time.sleep(0.6)
            # 3) 点工具栏图片按钮，打开本地上传弹窗
            btn = _bjh_eval_value(page, """
            (() => {
              const el = document.querySelector('.edui-for-insertimage');
              if (!el) return null;
              const r = el.getBoundingClientRect();
              if (r.width <= 0) return null;
              return {x: r.left + r.width / 2, y: r.top + r.height / 2};
            })()
            """, timeout=20)
            if not btn:
                detail["stage"] = "toolbar"
                detail["reason"] = "insertimage_button_not_found"
                details.append(detail)
                continue
            # 4) 点工具栏图片按钮并等弹窗就绪：首次点击偶发无响应（UEditor 焦点未落定），
            #    实测 3 张里有 1 张卡在 image_dialog_not_ready，所以允许重试点击。
            state = None
            for attempt in range(3):
                if attempt:
                    # 上一轮弹窗可能半开：先关掉再点，避免二次点击把弹窗 toggle 掉
                    _bjh_close_image_dialog(page, risk_level)
                    time.sleep(0.6)
                human_chrome_click(page, btn["x"], btn["y"], risk_level)
                for _ in range(12):
                    state = _bjh_eval_value(page, _BJH_IMAGE_DIALOG_EXPR, timeout=20) or {}
                    if state.get("open") and state.get("hasFileInput"):
                        break
                    time.sleep(0.5)
                if state and state.get("open") and state.get("hasFileInput"):
                    break
                detail["dialog_attempts"] = attempt + 1
            if not state or not state.get("open") or not state.get("hasFileInput"):
                detail["stage"] = "dialog"
                detail["reason"] = "image_dialog_not_ready"
                details.append(detail)
                continue
            # 5) 赋本地文件触发真实上传
            upload = _bjh_set_file_input(page, 'input[type="file"][accept*="image"]', image["path"])
            detail["upload"] = upload.get("ok")
            if not upload.get("ok"):
                detail["stage"] = "set_file"
                detail["reason"] = upload.get("reason")
                details.append(detail)
                _bjh_close_image_dialog(page, risk_level)
                continue
            # 6) 等上传完成，并继续等确认按钮从 disabled 变成可点：
            #    「N张上传成功」出现时按钮常常还没解禁，直接判定失败会白白丢掉这张图
            uploaded = False
            confirm = None
            confirm_wait = 0
            for _ in range(60):
                state = _bjh_eval_value(page, _BJH_IMAGE_DIALOG_EXPR, timeout=20) or {}
                if not state.get("open"):
                    break
                if state.get("failed"):
                    break
                if state.get("uploaded"):
                    uploaded = True
                    confirm = state.get("confirm")
                    if confirm:
                        break
                    confirm_wait += 1
                    if confirm_wait >= 25:
                        # 已给足解禁时间，再等下去只会拖垮整体发布节奏
                        break
                time.sleep(1.0)
            detail["uploaded"] = uploaded
            detail["confirm_wait"] = confirm_wait
            if not uploaded:
                detail["stage"] = "upload_wait"
                detail["reason"] = (state or {}).get("text") or "upload_not_confirmed"
                details.append(detail)
                _bjh_close_image_dialog(page, risk_level)
                continue
            # 7) 点确认，图片以平台图片块形式插入正文
            if not confirm:
                detail["stage"] = "confirm_button"
                detail["reason"] = "confirm_still_disabled" if (state or {}).get("confirmDisabled") else "confirm_not_found"
                detail["dialog_text"] = (state or {}).get("text")
                details.append(detail)
                _bjh_close_image_dialog(page, risk_level)
                continue
            human_chrome_click(page, confirm["x"], confirm["y"], risk_level)
            # 8) 等弹窗关闭且正文图片数增加
            done = False
            for _ in range(30):
                time.sleep(1.0)
                closed = _bjh_eval_value(page, _BJH_IMAGE_DIALOG_EXPR, timeout=20) or {}
                if closed.get("open"):
                    continue
                after = _bjh_eval_value(page, """
                (() => {
                  const f = document.querySelector('iframe#ueditor_0') ||
                    Array.from(document.querySelectorAll('iframe')).filter(x => {
                      try { return x.contentDocument && x.contentDocument.body; } catch (e) { return false; }
                    })[0];
                  const d = f && f.contentDocument;
                  if (!d || !d.body) return {count: -1};
                  return {count: d.body.querySelectorAll('img').length};
                })()
                """, timeout=20) or {}
                if (after.get("count") or 0) > before_imgs:
                    done = True
                    detail["img_count_after"] = after.get("count")
                    break
            detail["inserted"] = done
            if done:
                inserted += 1
            else:
                detail["stage"] = "verify_insert"
                detail["reason"] = "image_count_not_increased"
            details.append(detail)
            human_pause(risk_level, "step_pause")
        except RuntimeError as exc:
            detail["stage"] = "exception"
            detail["reason"] = str(exc)[:200]
            details.append(detail)
            app_log("warn", "baijiahao.body_material_insert_error", asset_id=image.get("id"), error=str(exc)[:200])
            # 异常时必须关掉图片弹窗：残留的 modal 会遮住后续封面选择与发布按钮
            close_state = _bjh_close_image_dialog(page, risk_level)
            detail["dialog_closed"] = close_state.get("closed")

    value = {"ok": inserted >= total, "inserted": inserted, "expected": total, "details": details,
             "via": "local_upload"}
    if inserted:
        app_log("info", "baijiahao.body_material_inserted", result=value, asset_ids=[i.get("id") for i in images])
    else:
        app_log("warn", "baijiahao.body_material_insert_failed", result=value)
    return value


def _bjh_close_image_dialog(page, risk_level="balanced"):
    """
    关闭图片上传弹窗（插图失败时清理现场，避免遮挡后续封面/发布操作）。

    参数:
        page: 百家号编辑页句柄。

    返回值:
        dict，包含 closed 状态。
    """
    try:
        btn = _bjh_eval_value(page, """
        (() => {
          const visible = el => { if (!el) return false; const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
          const modal = Array.from(document.querySelectorAll('.cheetah-modal-content')).filter(visible)[0];
          if (!modal) return null;
          const close = modal.querySelector('.cheetah-modal-close') ||
            Array.from(modal.querySelectorAll('button')).filter(visible)
              .map(el => { const r = el.getBoundingClientRect();
                return {t: String(el.innerText||'').trim(), x: r.left + r.width/2, y: r.top + r.height/2}; })
              .filter(b => b.t === '取消')[0];
          if (!close) return null;
          const r = close.getBoundingClientRect();
          return {x: r.left + r.width/2, y: r.top + r.height/2};
        })()
        """, timeout=20)
        if not btn:
            return {"closed": False, "reason": "no_dialog"}
        human_chrome_click(page, btn["x"], btn["y"], risk_level)
        time.sleep(1.2)
        return {"closed": True}
    except RuntimeError as exc:
        return {"closed": False, "reason": str(exc)[:160]}


def close_baijiahao_cover_dialog(page=None, risk_level="balanced"):
    """
    关闭百家号「选择封面」弹窗（封面失败降级发布前必须清理现场）。

    说明:
        封面弹窗会遮挡底部发布按钮（click_baijiahao_bottom_publish_button 里的
        dialogOpen() 一旦为真就直接不找「发布」），所以封面拿不到时不能就这么走，
        先把弹窗关掉，再让默认规则（无封面/自动取首图）走完发布。
        关闭优先点右上角 ✕（.cheetah-modal-close / [aria-label="Close"]），
        兜底点「取消」。

    参数:
        page: 百家号编辑页句柄，None 时自动取。

    返回值:
        dict，包含 closed 状态与 reason。
    """
    try:
        pg = page or get_target_chrome_page("baijiahao.baidu.com")
        btn = _bjh_eval_value(pg, """
        (() => {
          const visible = el => { if (!el) return false; const r = el.getBoundingClientRect();
            const s = getComputedStyle(el);
            return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'; };
          const txt = el => String((el.innerText || el.textContent || '') || '').trim().replace(/\\s+/g, ' ');
          const modal = Array.from(document.querySelectorAll('[role="dialog"],.cheetah-modal,.ant-modal,[class*="modal"]'))
            .filter(visible)
            .filter(el => /正文\\/本地上传|AI封图|免费正版图库|封面预览/.test(txt(el)))
            .sort((a,b) => b.getBoundingClientRect().width * b.getBoundingClientRect().height
                          - a.getBoundingClientRect().width * a.getBoundingClientRect().height)[0];
          if (!modal) return null;
          const close = modal.querySelector('.cheetah-modal-close')
            || modal.querySelector('[aria-label="Close"]')
            || modal.querySelector('.ant-modal-close')
            || modal.querySelector('.anticon-close')
            || Array.from(modal.querySelectorAll('button')).filter(visible)
                 .map(el => { const r = el.getBoundingClientRect();
                   return {el, t: txt(el), x: r.left + r.width/2, y: r.top + r.height/2}; })
                 .filter(b => b.t === '取消' || /^关闭$/.test(b.t))[0];
          if (!close) return null;
          const r = close.getBoundingClientRect();
          return {x: r.left + r.width/2, y: r.top + r.height/2, text: txt(close)};
        })()
        """, timeout=20)
        if not btn:
            return {"closed": False, "reason": "no_cover_dialog"}
        human_chrome_click(pg, btn["x"], btn["y"], risk_level)
        time.sleep(1.2)
        # 复核是否真的关掉了
        still = _bjh_eval_value(pg, """
        (() => {
          const visible = el => { if (!el) return false; const r = el.getBoundingClientRect();
            const s = getComputedStyle(el);
            return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'; };
          const txt = el => String((el.innerText || el.textContent || '') || '').trim().replace(/\\s+/g, ' ');
          return Array.from(document.querySelectorAll('[role="dialog"],.cheetah-modal,.ant-modal,[class*="modal"]'))
            .filter(visible)
            .some(el => /正文\\/本地上传|AI封图|免费正版图库|封面预览/.test(txt(el)));
        })()
        """, timeout=15)
        return {"closed": not still, "still_open": bool(still)}
    except RuntimeError as exc:
        return {"closed": False, "reason": str(exc)[:160]}


def verify_baijiahao_published(title, timeout=90, page=None):
    """
    用百家号自己的作品列表接口反查这篇标题到底有没有落库。

    说明:
        「点了发布按钮」不等于「发布成功」——之前正文没进编辑器状态时，点击毫无反应也不报错，
        流程却一路返回成功。这里以平台数据为准，查不到就是没发。

    参数:
        title: 文章标题。
        timeout: 轮询秒数，发布后列表有几秒延迟。
        page: 任一百家号页面句柄，可为空（自动取）。

    返回值:
        dict，含 published(bool)、status、found、errno、tried_seconds。
    """
    keyword = str(title or "").strip()
    if not keyword:
        return {"published": False, "reason": "标题为空，无法反查"}
    probe = keyword[:12]
    expression = """
    (async () => {
      const url = 'https://baijiahao.baidu.com/pcui/article/lists?currentPage=1&pageSize=20&search='
        + encodeURIComponent(%s) + '&type=&collection=&startDate=&endDate=';
      try {
        const resp = await fetch(url, {credentials: 'include', headers: {'Accept': 'application/json'}});
        const data = await resp.json();
        const list = ((data || {}).data || {}).list || [];
        const target = %s;
        const norm = v => String(v || '').replace(/\\s+/g, '');
        const want = norm(target);
        // 列表已经用标题前 12 字搜过了，所以放宽到前缀/包含：
        // 平台会把标题改写成重复、加后缀或去空格，只认完全相等会把已发布的作品误判为失败
        const modes = [['exact', t => t === want], ['prefix', t => t.indexOf(want) === 0], ['contains', t => t.indexOf(want) >= 0]];
        let hit = null;
        let match = null;
        for (const item of modes) {
          hit = want ? list.find(row => item[1](norm(row.title))) : null;
          if (hit) { match = item[0]; break; }
        }
        return {
          errno: (data || {}).errno,
          total: list.length,
          match: match,
          hit: hit ? {title: hit.title, status: hit.status, publish_at: hit.publish_at, id: hit.id} : null,
          titles: list.slice(0, 5).map(item => String(item.title || '').slice(0, 40)),
        };
      } catch (error) {
        return {error: String(error && error.message || error)};
      }
    })()
    """ % (json.dumps(probe), json.dumps(keyword))
    started = time.time()
    last = None
    while time.time() - started < timeout:
        try:
            target_page = get_target_chrome_page("baijiahao.baidu.com") if page is None else page
            result = send_chrome_command(target_page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=30)
            last = result.get("result", {}).get("result", {}).get("value") or {}
        except RuntimeError as exc:
            last = {"error": str(exc)}
            page = None
        if last.get("hit"):
            hit = last["hit"]
            app_log("info", "baijiahao.publish_verified", title=hit.get("title"), status=hit.get("status"), match=last.get("match"))
            return {"published": True, "status": hit.get("status"), "found": hit,
                    "match": last.get("match"),
                    "tried_seconds": round(time.time() - started, 1)}
        time.sleep(5.0)
    app_log("warn", "baijiahao.publish_not_found", title=keyword[:40], state=last or {})
    return {"published": False, "reason": "百家号作品列表里查不到这篇标题", "state": last or {},
            "tried_seconds": round(time.time() - started, 1)}


