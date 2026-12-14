# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.

CHROME_WINDOW_LOCK = threading.Lock()

# noVNC 桌面分辨率兜底值。实际以 get_chrome_screen_size() 读到的真实屏幕为准 ——
# 这两个常量曾经和 Xvfb 的 -screen（1440x900）不一致，窗口比桌面高，底部点不到。
CHROME_WINDOW_WIDTH = int(os.environ.get("CHROME_WINDOW_WIDTH", "1440"))
CHROME_WINDOW_HEIGHT = int(os.environ.get("CHROME_WINDOW_HEIGHT", "1100"))

# 冷启动 Chrome 后等待调试端口就绪的秒数。本机（CentOS 6 + glibc 覆盖层）实测
# 首次启动要 20~30 秒才开始监听 9222，原来的 12 秒必然超时。
CHROME_COLD_START_TIMEOUT = float(os.environ.get("CHROME_COLD_START_TIMEOUT", "60"))


def get_chrome_screen_size(page):
    """
    读取 Chrome 所在 X 桌面的真实分辨率（screen.width/height）。

    参数:
        page: Chrome DevTools 页面元信息。

    返回值:
        (width, height) 元组；读不到时返回 None。
    """
    try:
        response = send_chrome_command(
            page["webSocketDebuggerUrl"],
            "Runtime.evaluate",
            {
                "expression": "JSON.stringify([screen.width, screen.height])",
                "returnByValue": True,
            },
            timeout=5,
        )
        value = ((response.get("result") or {}).get("result") or {}).get("value")
        width, height = json.loads(value)
        if width and height:
            return int(width), int(height)
    except Exception:
        pass
    return None


def normalize_chrome_window(page):
    """把窗口归位到桌面左上角并铺满 noVNC 桌面，避免多个 --new-window 窗口级联堆在屏幕边缘。"""
    try:
        target_id = page.get("id")
        ws_url = page.get("webSocketDebuggerUrl")
        if not target_id or not ws_url:
            return {"ok": False, "reason": "missing_page"}
        info = send_chrome_command(
            ws_url, "Browser.getWindowForTarget", {"targetId": target_id}, timeout=5
        ).get("result") or {}
        window_id = info.get("windowId")
        if window_id is None:
            return {"ok": False, "reason": "window_not_found"}
        # 窗口尺寸以真实桌面为准：写死的尺寸一旦比桌面大，超出的部分落在桌面外，
        # noVNC 里既看不到也点不到（登录页底部的按钮就是这么丢的）。
        width, height = get_chrome_screen_size(page) or (CHROME_WINDOW_WIDTH, CHROME_WINDOW_HEIGHT)
        # 先退出最大化/最小化状态，再设置明确的位置和尺寸
        send_chrome_command(
            ws_url, "Browser.setWindowBounds",
            {"windowId": window_id, "bounds": {"windowState": "normal"}},
            timeout=5,
        )
        send_chrome_command(
            ws_url, "Browser.setWindowBounds",
            {
                "windowId": window_id,
                "bounds": {
                    "left": 0,
                    "top": 0,
                    "width": width,
                    "height": height,
                    "windowState": "normal",
                },
            },
            timeout=5,
        )
        return {"ok": True, "windowId": window_id, "width": width, "height": height}
    except Exception as exc:
        return {"ok": False, "reason": str(exc)[:180]}


def _bring_chrome_page_to_front(url, timeout=12):
    """Wait for the requested tab and activate it in the shared noVNC desktop."""
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        try:
            pages = get_chrome_pages()
            matches = [
                page for page in pages
                if page.get("type") == "page"
                and page.get("webSocketDebuggerUrl")
                and (page.get("url") == url or page.get("url", "").startswith(url))
            ]
            if matches:
                page = matches[-1]
                send_chrome_command(page["webSocketDebuggerUrl"], "Page.bringToFront")
                return page
        except Exception as exc:
            last_error = exc
        time.sleep(0.3)
    if last_error:
        raise RuntimeError("Chrome 登录窗口未就绪: " + str(last_error))
    raise RuntimeError("Chrome 登录窗口启动超时")


def _resolve_chrome_binary():
    """定位本机 Chrome 可执行文件。

    standalone 交付包跑在 Linux 容器里，Chrome 是 playwright 装的那一份，
    所以原代码直接取 playwright.chromium.executable_path。嵌进工作台后跑在
    Windows 本机（和媒体发帖共用同一个 Chrome + profile），playwright 并没有装，
    这里按平台找系统 Chrome，找不到才退回 playwright（保留交付包部署形态）。
    """
    for key in ("WB_CHROME", "CHROME_PATH"):
        env_bin = str(os.environ.get(key) or "").strip()
        if env_bin and os.path.isfile(env_bin):
            return env_bin
    if os.name == "nt":
        candidates = [
            os.path.join(os.environ.get("ProgramFiles", "C:\\Program Files"),
                         "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)"),
                         "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""),
                         "Google", "Chrome", "Application", "chrome.exe"),
        ]
    elif sys.platform == "darwin":
        candidates = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    else:
        candidates = ["/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
                      "/usr/local/bin/google-chrome"]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            return playwright.chromium.executable_path
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("未找到 Google Chrome，请确认已安装（或用环境变量 WB_CHROME 指定路径）") from exc


def chrome_debug_port_alive(timeout=1.5):
    """判断 Chrome 远程调试端口是否已在监听，即浏览器是否已经在跑。"""
    try:
        with urllib.request.urlopen(
            "http://127.0.0.1:%d/json/version" % CHROME_REMOTE_DEBUGGING_PORT,
            timeout=timeout,
        ) as response:
            return response.status == 200
    except Exception:
        return False


def open_chrome_tab(url, timeout=30):
    """
    在已运行的 Chrome 里新开一个标签页（走 DevTools HTTP 接口）。

    不能用 `chrome <url>` 命令行代替：浏览器已经在跑时，新进程只会打印
    "Opening in existing browser session." 然后退出，并不会真的打开页面。

    参数:
        url: 需要打开的页面地址。
        timeout: 等待调试端口可用并成功开页的秒数。

    返回值:
        dict，新建标签页的 DevTools 元信息。

    异常:
        RuntimeError: 调试端口不可用或开页失败时抛出。
    """
    endpoint = "http://127.0.0.1:%d/json/new?%s" % (CHROME_REMOTE_DEBUGGING_PORT, url)
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        for method in ("PUT", "GET"):
            try:
                req = urllib.request.Request(endpoint, method=method)
                with urllib.request.urlopen(req, timeout=5) as response:
                    return json.loads(response.read().decode("utf-8"))
            except Exception as exc:
                last_error = exc
        time.sleep(0.5)
    raise RuntimeError("无法连接 Chrome 调试端口，请先重新打开发布页: " + str(last_error))


# ── 按账号隔离浏览器环境（每个账号一个 user-data-dir）────────────────────────
CHROME_PROFILES_DIR = os.path.join(DATA_DIR, "chrome-profiles")
CHROME_DEFAULT_PROFILE_KEY = "default"


def resolve_chrome_profile_dir(profile_key=None):
    """profile_key -> user-data-dir。default/空 用原来那个共享目录，其余放 chrome-profiles/<key>。"""
    key = str(profile_key or "").strip()
    if not key or key == CHROME_DEFAULT_PROFILE_KEY:
        return CHROME_USER_DATA_DIR
    safe = re.sub(r"[^A-Za-z0-9_-]", "-", key)[:64] or "profile"
    return os.path.join(CHROME_PROFILES_DIR, safe)


_CHROME_PROC_CACHE = {"ts": 0.0, "items": []}


def _chrome_main_processes_windows():
    """
    Windows 下的等价实现：用 PowerShell 查 chrome.exe 命令行，筛出带调试端口的主进程。

    原实现读 `/proc/<pid>/cmdline` 并匹配 `chrome-linux64/chrome`，在 Windows 上必然返回空。
    后果不是「功能少一点」，而是两个真 bug：
      - `current_chrome_profile_key()` 恒为 None（登录态/配额绑不上账号）；
      - `stop_chrome()` 一个进程都关不掉，换账号 profile 时旧 Chrome 不死、新 profile 起不来。
    """
    import subprocess as _subprocess
    import time as _time

    now = _time.time()
    if now - _CHROME_PROC_CACHE["ts"] < 2.0:
        return list(_CHROME_PROC_CACHE["items"])
    found = []
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        "Where-Object { $_.CommandLine -like '*--remote-debugging-port=%d*' -and "
        "$_.CommandLine -notlike '*--type=*' } | "
        "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }"
    ) % CHROME_REMOTE_DEBUGGING_PORT
    try:
        proc = _subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, timeout=20,
        )
        out = (proc.stdout or b"").decode("utf-8", "replace")
    except Exception:
        return found
    for line in out.splitlines():
        line = line.strip()
        if "|" not in line:
            continue
        pid_text, cmdline = line.split("|", 1)
        if not pid_text.strip().isdigit():
            continue
        profile_dir = ""
        for part in cmdline.split():
            if part.startswith("--user-data-dir="):
                profile_dir = part.split("=", 1)[1].strip('"')
                break
        if profile_dir and os.path.abspath(profile_dir).startswith(os.path.abspath(DATA_DIR)):
            found.append((int(pid_text), profile_dir))
    _CHROME_PROC_CACHE["ts"] = now
    _CHROME_PROC_CACHE["items"] = list(found)
    return found


def _cdp_browser_close(port=None, timeout=6):
    """通过 CDP `Browser.close` 优雅关闭 Chrome —— 退出前会把 profile（含 cookie）flush 到磁盘。

    🔴 为什么不用 taskkill 的 WM_CLOSE：窗口被 `hide_chrome_page_window()` 藏到屏幕外、
    或本来就没有可见主窗口时，WM_CLOSE 根本送不到，只能退化到 `/F` 强杀 ——
    而强杀正是「明明登录过、下次又没了」的第二个来源（实测 Chrome 对 WM_CLOSE 不响应，
    8 秒后依旧 9222 在线）。
    """
    import json as _json
    import urllib.request as _urlreq

    port = int(port or CHROME_REMOTE_DEBUGGING_PORT)
    try:
        with _urlreq.urlopen("http://127.0.0.1:%d/json/version" % port, timeout=3) as resp:
            info = _json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": "no_debug_port", "error": str(exc)[:80]}
    ws_url = str(info.get("webSocketDebuggerUrl") or "")
    if not ws_url:
        return {"ok": False, "reason": "no_browser_ws"}
    try:
        # 发出去就够，Browser.close 会让 ws 直接断，不要等正常响应
        send_chrome_command(ws_url, "Browser.close", {}, timeout=timeout)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "reason": "cdp_browser_close"}


def _stop_chrome_windows(targets, timeout=8.0):
    """
    关 Windows 上的 Chrome，优先级：CDP Browser.close（会 flush cookie）→
    taskkill 不带 /F（WM_CLOSE）→ 最后才 /F 强杀。强杀会丢掉最近的登录态。
    """
    import subprocess as _subprocess
    import time as _time

    closed = _cdp_browser_close()
    if closed.get("ok"):
        deadline = _time.time() + max(2.0, float(timeout))
        while _time.time() < deadline:
            _CHROME_PROC_CACHE["ts"] = 0.0
            if not _chrome_main_processes():
                return len(targets)
            _time.sleep(0.3)
    for pid, _ in targets:
        try:
            _subprocess.run(["taskkill", "/PID", str(pid), "/T"], capture_output=True, timeout=12)
        except Exception:
            pass
    deadline = _time.time() + max(2.0, float(timeout))
    while _time.time() < deadline:
        _CHROME_PROC_CACHE["ts"] = 0.0
        if not _chrome_main_processes():
            return len(targets)
        _time.sleep(0.3)
    for pid, _ in _chrome_main_processes():
        try:
            _subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=12)
        except Exception:
            pass
    _CHROME_PROC_CACHE["ts"] = 0.0
    return len(targets)


def _chrome_main_processes():
    """只返回本应用 data/ 下、跑着调试端口的主进程 [(pid, user_data_dir)]。"""
    if os.name == "nt":
        return _chrome_main_processes_windows()
    found = []
    try:
        pids = [name for name in os.listdir("/proc") if name.isdigit()]
    except Exception:
        return found
    for name in pids:
        try:
            with open("/proc/%s/cmdline" % name, "rb") as handle:
                raw = handle.read()
        except OSError:
            continue
        if b"chrome-linux64/chrome" not in raw or b"--type=" in raw:
            continue
        if ("--remote-debugging-port=%d" % CHROME_REMOTE_DEBUGGING_PORT).encode() not in raw:
            continue
        profile_dir = ""
        for part in raw.split(b"\0"):
            text = part.decode("utf-8", "replace")
            if text.startswith("--user-data-dir="):
                profile_dir = text.split("=", 1)[1]
                break
        if not profile_dir:
            continue
        if os.path.abspath(profile_dir).startswith(os.path.abspath(DATA_DIR)):
            found.append((int(name), profile_dir))
    return found


def current_chrome_profile_dir():
    """当前桌面上那个 Chrome 用的是哪个 user-data-dir；没在跑返回 None。"""
    processes = _chrome_main_processes()
    return processes[0][1] if processes else None


def current_chrome_profile_key():
    """把 user-data-dir 反解成 profile_key（chrome-profiles/<key> -> key，其余都是 default）。"""
    profile_dir = current_chrome_profile_dir()
    if not profile_dir:
        return None
    if os.path.abspath(profile_dir) == os.path.abspath(CHROME_USER_DATA_DIR):
        return CHROME_DEFAULT_PROFILE_KEY
    return os.path.basename(os.path.normpath(profile_dir))


def stop_chrome(timeout=8.0):
    """关掉本应用的 Chrome（换 profile 用）。返回被终止的主进程数。"""
    import signal

    targets = _chrome_main_processes()
    if not targets:
        return 0
    if os.name == "nt":
        return _stop_chrome_windows(targets, timeout)
    for pid, _ in targets:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.time() + timeout
    while time.time() < deadline and _chrome_main_processes():
        time.sleep(0.3)
    for pid, _ in _chrome_main_processes():
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    deadline = time.time() + 3
    while time.time() < deadline and _chrome_main_processes():
        time.sleep(0.2)
    return len(targets)


def _spawn_detached(args, cwd=None):
    """启动一个脱离当前进程树的进程（Windows 用 WMI `Win32_Process.Create`）。

    🔴 为什么不能用 `subprocess.Popen`：媒体子应用重启时是 `taskkill /T` 杀进程树，
    Popen 出来的 Chrome 是子进程，会被一起带走（实测：重启媒体应用后 9222 直接没了）。
    用户正在扫码登录的窗口突然消失，登录态自然就「存不住」。`DETACHED_PROCESS` 挡不住
    这种树杀，只有 WMI 创建出来的进程是真正独立的。
    """
    import subprocess as _subprocess

    if os.name != "nt":
        return _subprocess.Popen(args, start_new_session=True, cwd=cwd)
    cmdline = " ".join('"%s"' % a if (" " in a or not a) else a for a in args)
    workdir = cwd or os.path.dirname(args[0]) or os.getcwd()
    script = (
        "([wmiclass]'Win32_Process').Create('"
        + cmdline.replace("'", "''")
        + "', '"
        + str(workdir).replace("'", "''")
        + "') | Select-Object -ExpandProperty ProcessId"
    )
    try:
        _subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, timeout=25,
        )
    except Exception as exc:  # noqa: BLE001
        # WMI 不可用时退回普通启动：至少能开，只是会被父进程树连坐
        app_log("warn", "chrome.spawn_fallback", error=str(exc)[:120])
        return _subprocess.Popen(args, start_new_session=True, cwd=cwd)
    return None


def open_in_chrome(url, profile_key=None, force_profile=False):
    """
    用本机 Chrome 打开指定页面。

    参数:
        url: 需要打开的页面地址。
        profile_key: 账号专属浏览器环境的 key（如 acct-13）。
            - 传了具体 key：切到这个账号自己的 user-data-dir（必要时重启 Chrome）。
            - 空 / "default"：不主动切环境 —— 在跑就用当前桌面上那个，没跑就起默认的。
        force_profile: 为 True 时即使 profile_key 是 "default" 也强制切过去。

    返回值:
        dict，包含 ok、browser、url、user_data_dir、profile_key、switched。

    异常:
        RuntimeError: 当系统无法启动 Chrome 或打开页面时抛出。
    """
    requested = str(profile_key or "").strip()
    with CHROME_WINDOW_LOCK:
        switched = False
        if (not requested or requested == CHROME_DEFAULT_PROFILE_KEY) and not force_profile:
            # 不主动切：复用当前桌面上的环境，避免把抓取任务正在用的 profile 顶掉
            running = chrome_debug_port_alive()
            active_dir = current_chrome_profile_dir() if running else None
            target_dir = active_dir or CHROME_USER_DATA_DIR
            effective_key = current_chrome_profile_key() if active_dir else CHROME_DEFAULT_PROFILE_KEY
        else:
            effective_key = requested
            target_dir = resolve_chrome_profile_dir(requested)
            running = chrome_debug_port_alive()
            active_dir = current_chrome_profile_dir() if running else None
            if running and active_dir and os.path.abspath(active_dir) != os.path.abspath(target_dir):
                app_log("info", "chrome.profile_switch", from_dir=active_dir, to_dir=target_dir)
                stop_chrome()
                running = False
                switched = True

        os.makedirs(target_dir, exist_ok=True)
        if not running:
            for name in ("SingletonCookie", "SingletonLock", "SingletonSocket"):
                try:
                    os.unlink(os.path.join(target_dir, name))
                except FileNotFoundError:
                    pass
        try:
            if not running:
                chrome_binary = _resolve_chrome_binary()
                chrome_args = [
                    chrome_binary,
                    "--user-data-dir=" + target_dir,
                    "--remote-debugging-address=127.0.0.1",
                    "--remote-debugging-port=%d" % CHROME_REMOTE_DEBUGGING_PORT,
                    "--remote-allow-origins=*",
                    "--disable-blink-features=AutomationControlled",
                    "--disable-dev-shm-usage",
                    "--no-sandbox",
                    # 首启流程会弹 chrome://intro/ 并吞掉命令行里的 URL，冷启动也明显更慢
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--new-window",
                    # 目标页直接当启动参数：原来这里只开一个空白窗口，紧接着又
                    # open_chrome_tab(url) 再开一个 —— 用户看到的就是两个标签页。
                    url,
                ]
                proxy_server = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
                if proxy_server:
                    chrome_args.append("--proxy-server=" + proxy_server)
                _spawn_detached(chrome_args)
                wait_for_chrome_debug_port(timeout=CHROME_COLD_START_TIMEOUT)
                # 冷启动那一页就是要用的页，复用；只有它没起来才补开一个
                try:
                    page = find_chrome_page_by_url(url, timeout=15)
                except Exception:
                    page = open_chrome_tab(url)
            else:
                page = open_chrome_tab(url)
            try:
                page = _bring_chrome_page_to_front(url, timeout=15)
            except Exception as exc:
                # 标签页已经开出来了，只是没聚焦成功，不阻断主流程
                app_log("warn", "chrome.bring_to_front_failed", url=url, error=str(exc))
            normalize_chrome_window(page)
        except Exception as exc:
            raise RuntimeError("无法启动容器内 Chromium 浏览器: " + str(exc)) from exc
    return {
        "ok": True,
        "browser": "Google Chrome",
        "url": url,
        "title": page.get("title", ""),
        "user_data_dir": target_dir,
        "profile_key": effective_key,
        "switched": switched,
        "remote_debugging_port": CHROME_REMOTE_DEBUGGING_PORT,
    }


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
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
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
        urllib.request.urlopen(close_url, timeout=3).read()
        app_log("info", "chrome.page_closed", reason=reason, url=url)
        return {"ok": True, "reason": reason, "url": url, "page_id": page_id}
    except Exception as exc:
        app_log("warn", "chrome.page_close_failed", reason=reason, url=url, error=str(exc))
        return {"ok": False, "reason": reason, "url": url, "page_id": page_id, "error": str(exc)}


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
        if (/发布|创作|新建|add|plus|create|publish/i.test(descriptor)) score += 40;
        if (r.width >= 18 && r.width <= 80 && r.height >= 18 && r.height <= 80) score += 20;
        if (r.left < 120) score += 45;
        if (r.left < 80) score += 25;
        if (r.top > 160) score += 10;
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
        if (/发布|创作|新建|创建|add|plus|create|publish/i.test(desc)) score += 80;
        if (/icon|svg|btn|button/i.test(desc)) score += 20;
        if (r.width >= 16 && r.width <= 96 && r.height >= 16 && r.height <= 96) score += 45;
        if (r.left < 92) score += 80;
        else if (r.left < 150) score += 45;
        else if (r.left < 230) score += 18;
        if (r.top > 70 && r.top < 360) score += 30;
        if (/首页|内容管理|数据|收益|设置|消息|客服|搜索|登录|退出/.test(t)) score -= 110;
        if (/图文|视频|动态/.test(t)) score -= 60;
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


def _probe_baijiahao_page(page):
    """
    探测某个百家号标签页的当前状态：是否已加载、是否已在编辑器、是否可见"图文"入口。

    参数:
        page: Chrome DevTools 页面元信息字典。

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
        })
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


def click_baijiahao_graphic_tab(force_new=False):
    """
    保证百家号处于图文编辑器状态。逻辑：
      1. 扫描所有百家号标签页，若已存在图文编辑器，直接 skip；
      2. 否则严格按左侧 + 号 -> 图文菜单进入。

    参数:
        force_new: True 时强制从工作台左侧 + 号新建，不复用已有编辑页。

    返回值:
        dict，已在编辑器返回 {"ok": True, "skipped": True}；否则返回点击结果。

    异常:
        RuntimeError: 所有标签页都既不在编辑器也找不到"图文"入口时抛出。
    """
    deadline = time.time() + 25
    last_states = []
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
            # 不能把 type=article（文章编辑器）当作图文编辑器
            if not force_new and "/builder/rc/edit" in url and "type=article" not in url:
                editor_page = p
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
        if creation_page:
            last_err = None
            try:
                app_log("info", "baijiahao.left_plus_entry", url=creation_page.get("url"))
                result = click_baijiahao_left_plus_then_graphic(creation_page, risk_level="balanced")
                return result
            except RuntimeError as exc:
                last_err = exc
            app_log("warn", "baijiahao.left_plus_entry_failed", error=str(last_err))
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
    result = open_in_chrome(publish_url)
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


def close_extra_baijiahao_pages(keep_page=None):
    """
    关闭多余的百家号首页/工作台页，避免后续 CDP 操作命中错误标签页。

    参数:
        keep_page: 需要保留的编辑页元信息，可为空。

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
            # 只关首页/工作台/空白页；不关其它编辑页，避免误删用户正在看的内容。
            if "/builder/rc/edit" in url:
                continue
            if "/builder/rc/home" in url or "/builder/rc" in url or url.rstrip("/") == "https://baijiahao.baidu.com":
                try:
                    close_url = "http://127.0.0.1:%d/json/close/%s" % (CHROME_REMOTE_DEBUGGING_PORT, p.get("id"))
                    urllib.request.urlopen(close_url, timeout=3).read()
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
          if (el.tagName === 'BODY') {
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
        const iframe = document.querySelector('#edui1_iframeholder iframe') || document.querySelector('iframe#ueditor_0');
        const contentDoc = iframe && (iframe.contentDocument || iframe.contentWindow.document);
        const contentEl = contentDoc && contentDoc.body;
        const textInputs = Array.from(document.querySelectorAll('input, textarea'));
        const editableNodes = Array.from(document.querySelectorAll('[contenteditable="true"]'));
        const titleRelatedNodes = Array.from(document.querySelectorAll('[class*="title"], [placeholder*="标题"], [aria-label*="标题"]'));
        const clearNode = el => {
          if (!el || !visible(el)) return false;
          if (el === contentEl || el.tagName === 'BODY') return false;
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
        const titleContainer = document.querySelector('[class*="client_components_titleInput"], [class*="client_pages_edit_components_titleInput"]');
        const titleEditor = titleContainer && titleContainer.querySelector('[contenteditable="true"]');
        const titleSimulator = titleContainer && titleContainer.querySelector('textarea');
        const writeReactTextarea = (textarea, value) => {
          if (!textarea) return false;
          const proto = Object.getPrototypeOf(textarea);
          const setter = Object.getOwnPropertyDescriptor(proto, 'value') && Object.getOwnPropertyDescriptor(proto, 'value').set;
          if (setter) setter.call(textarea, value); else textarea.value = value;
          textarea.dispatchEvent(new Event('input', {bubbles: true}));
          textarea.dispatchEvent(new Event('change', {bubbles: true}));
          return true;
        };
        const insertViaExecCommand = (editor, value) => {
          if (!editor) return false;
          try {
            editor.focus();
            const range = document.createRange();
            range.selectNodeContents(editor);
            const sel = window.getSelection();
            sel.removeAllRanges();
            sel.addRange(range);
            document.execCommand('delete', false, null);
            document.execCommand('insertText', false, value);
            return true;
          } catch (e) { return false; }
        };
        let titleEl = null;
        let titleViaSimulator = false;
        if (titleEditor) {
          // Clear via execCommand first to avoid leftover draft
          insertViaExecCommand(titleEditor, title);
          if (titleSimulator) writeReactTextarea(titleSimulator, title);
          titleEl = titleEditor;
          titleViaSimulator = true;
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
        if (!titleEl) titleEl = titlePool.find(isTitleLike);
        const titleOk = setValue(titleEl, title);
        const contentOk = setValue(contentEl, content);
        let actualTitleText = '';
        if (titleSimulator && titleSimulator.value) {
          actualTitleText = String(titleSimulator.value || '');
        } else if (titleEl) {
          actualTitleText = String((/^(INPUT|TEXTAREA)$/.test(titleEl.tagName) ? titleEl.value : (titleEl.innerText || titleEl.textContent)) || '');
        }
        const actualContentLength = contentEl ? String(contentEl.value || contentEl.innerText || contentEl.textContent || '').trim().length : 0;
        return {
          titleOk,
          contentOk,
          actualTitleLength: actualTitleText.length,
          actualTitleText,
          actualContentLength,
          titleSelector: titleEl ? (titleEl.tagName + (titleEl.id ? '#' + titleEl.id : '') + (titleEl.className ? '.' + String(titleEl.className).replace(/\s+/g, '.') : '')) : null,
          contentSelector: contentEl ? 'IFRAME#ueditor_0 BODY' : null,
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
    result = run_on_baijiahao_editor_page(page, expression, timeout=30, await_promise=True, retry_timeout=12)
    value = result.get("result", {}).get("result", {}).get("value")
    if not value or not value.get("titleOk") or not value.get("contentOk"):
        raise RuntimeError("未能完整写入标题或正文: " + json.dumps(value, ensure_ascii=False))
    if value.get("actualTitleText") != article["title"]:
        raise RuntimeError("标题写入异常，当前标题内容与测试标题不一致: " + json.dumps(value, ensure_ascii=False))
    if value.get("actualTitleLength", 0) > 64:
        raise RuntimeError("标题写入异常，当前标题框长度超过 64，疑似正文被写入标题框: " + json.dumps(value, ensure_ascii=False))
    return {"ok": True, "title": page.get("title"), "url": page.get("url"), "fill_result": value}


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


def _toutiao_cover_keyword_queries(article):
    """为头条免费正版图片准备多轮搜索词，命中少时自动降级到泛化词。"""
    keywords = _article_cover_keywords(article)
    queries = []
    title = article.get("title", "")

    def add(value):
        value = re.sub(r"\s+", " ", str(value or "")).strip()
        if value and value not in queries:
            queries.append(value)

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


def select_baijiahao_ai_cover_image(article, risk_level="balanced"):
    """
    按固定流程选择百家号 AI 封图：
    滚到下方 -> 点击选择封面图片 -> AI封图 tab -> 右侧一键生成 -> 等待生成 -> 右下角确定。

    参数:
        article: dict，包含 title/content。
        risk_level: 风控等级。

    返回值:
        dict，包含每一步结果。

    异常:
        RuntimeError: 任一关键步骤失败时抛出。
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
          const r2 = hit.el.getBoundingClientRect();
          return {text:hit.text, originalText:hit.originalText, score:hit.score, cursor:hit.cursor, cls:hit.cls, x:r2.left+r2.width/2, y:r2.top+r2.height/2, top:Math.round(r2.top), left:Math.round(r2.left), w:Math.round(r2.width), h:Math.round(r2.height), pass};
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
            raise RuntimeError("点击“选择封面”后未打开封面窗口: " + json.dumps({"cover_entry": cover_entry, "modal": modal_state}, ensure_ascii=False)[:600])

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
    for _ in range(10):
        ai_tab = eval_on_page(ai_tab_expr, timeout=20)
        if ai_tab:
            break
        time.sleep(0.6)
    if not ai_tab:
        raise RuntimeError("已打开封面窗口，但未找到“AI封图”tab")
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
      const dialogRect = dialog ? dialog.getBoundingClientRect() : {left:0, top:0, width:window.innerWidth, height:window.innerHeight, right:window.innerWidth, bottom:window.innerHeight};
      const nodes = Array.from(root.querySelectorAll('button,a,span,div,[role="button"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const cls = String(el.className || '');
        let score = 0;
        if (/^根据全文智能生成封面$/.test(t)) score += 220;
        else if (/根据全文智能生成封面/.test(t)) score += 150;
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
    prompt_box = eval_on_page(prompt_expr, timeout=20)
    if prompt_box and not smart_cover:
        steps.append({"action": "locate_ai_cover_prompt", "hit": prompt_box, "prompt": prompt})
        human_chrome_click(page, prompt_box["x"], prompt_box["y"], risk_level)
        human_insert_text(page, prompt, risk_level)
        human_pause(risk_level, "hover_pause")
    else:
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
    generate_button = eval_on_page(generate_expr, timeout=20)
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
    deadline = time.time() + 180
    while time.time() < deadline:
        ready = eval_on_page(ready_expr, timeout=20) or {}
        if ready.get("ready"):
            break
        time.sleep(3.0)
    if not ready or not ready.get("ready"):
        raise RuntimeError("等待 AI封图生成超时，最后状态: " + json.dumps(ready or {}, ensure_ascii=False)[:500])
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
      const waitCoverGone = async (maxMs) => {
        const deadline = Date.now() + maxMs;
        while (Date.now() < deadline) {
          if (!dialogOpen()) return true;
          await sleep(80);
        }
        return !dialogOpen();
      };
      const settleWait = FAST_AFTER_COVER ? 700 : 1800;
      const coverGone = await waitCoverGone(settleWait);
      if (FAST_AFTER_COVER) {
        await sleep(2000);
        const delayed = findPublish();
        if (delayed) {
          return {
            x: delayed.x,
            y: delayed.y,
            top: delayed.top,
            left: delayed.left,
            score: delayed.score,
            mode: 'delayed-visible',
            coverGone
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
    return {"ok": True, "title": page.get("title"), "url": page.get("url"), "x": x, "y": y, "waited_seconds": waited, "qps_limit": POST_QPS_LIMIT, "mode": value.get("mode"), "cover_gone": value.get("coverGone")}


