# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.

@app.route("/api/tasks", methods=["GET"])
def list_tasks():
    with get_db() as conn:
        rows = conn.execute("""
            SELECT t.*,
                   a.title  AS article_title,
                   ac.platform AS account_platform,
                   ac.username AS account_username
            FROM publish_tasks t
            LEFT JOIN articles a  ON t.article_id  = a.id
            LEFT JOIN accounts ac ON t.account_id = ac.id
            ORDER BY t.created_at DESC
        """).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        platform = d.get("account_platform", "")
        d["account_platform"] = PLATFORM_NAMES.get(platform, platform)
        result.append(d)
    return jsonify(result)


@app.route("/api/tasks", methods=["POST"])
def create_tasks():
    data        = request.get_json()
    article_id  = data.get("article_id")
    account_ids = data.get("account_ids", [])
    sched_time  = data.get("scheduled_time")
    risk_level  = data.get("risk_level") or DEFAULT_RISK_LEVEL

    with get_db() as conn:
        article = conn.execute("SELECT id, title, content, summary FROM articles WHERE id=?", (article_id,)).fetchone()
        if not article:
            return jsonify({"detail": "文章不存在"}), 404
        try:
            assert_not_political_content(row_to_dict(article), "创建发布任务")
        except RuntimeError as exc:
            return jsonify({"detail": str(exc), "blocked": True}), 400

        created = 0
        task_ids = []
        for acc_id in account_ids:
            acc = conn.execute("SELECT id FROM accounts WHERE id=?", (acc_id,)).fetchone()
            if not acc:
                continue
            cur = conn.execute(
                "INSERT INTO publish_tasks (article_id, account_id, scheduled_time, risk_level) VALUES (?,?,?,?)",
                (article_id, acc_id, sched_time, risk_level)
            )
            task_ids.append(cur.lastrowid)
            created += 1
        conn.commit()

    for task_id in task_ids:
        schedule_publish_task(task_id)
    return jsonify({"ok": True, "created": created, "task_ids": task_ids, "qps_limit": POST_QPS_LIMIT}), 201


@app.route("/api/tasks/<int:task_id>", methods=["DELETE"])
def delete_task(task_id):
    with get_db() as conn:
        conn.execute("DELETE FROM publish_tasks WHERE id=?", (task_id,))
        conn.commit()
    return jsonify({"ok": True})


@app.route("/api/tasks/<int:task_id>/status", methods=["PATCH"])
def update_task_status(task_id):
    data      = request.get_json()
    status    = data.get("status")
    result_url = data.get("result_url")
    error_msg  = data.get("error_msg")
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_db() as conn:
        conn.execute(
            "UPDATE publish_tasks SET status=?, result_url=?, error_msg=?, actual_time=? WHERE id=?",
            (status, result_url, error_msg, now if status == "success" else None, task_id)
        )
        if status == "success":
            row = conn.execute("SELECT article_id FROM publish_tasks WHERE id=?", (task_id,)).fetchone()
            if row:
                article_id = row["article_id"]
            else:
                article_id = None
        else:
            article_id = None
        conn.commit()
    if article_id:
        mark_article_published(article_id, source="task_status_api:%s" % task_id)
    return jsonify({"ok": True})


# ══════════════════════════════════════════════════════════════════════════════
# 热点 API
# ══════════════════════════════════════════════════════════════════════════════
def _load_newsnow_sources():
    """读取 media/newsnow 的源配置，暴露 hottest / realtime 热榜源。

    NewsNow 中未声明 type 的源默认视为 hottest；realtime 也是热榜，
    两者都应在前端可选。仅跳过 redirect（指向其它已列出的源）。
    """
    try:
        with open(NEWSNOW_SOURCES_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as exc:
        app_log("error", "newsnow.sources_load_failed", error=str(exc), path=NEWSNOW_SOURCES_PATH)
        return []

    result = []
    for key, meta in raw.items():
        # redirect 别名源（如 bilibili -> bilibili-hot-search）仍保留展示，
        # 抓取时跟随 redirect 到真实源，避免「未知热榜源」500
        src_type = meta.get("type") or "hottest"
        if src_type not in ("hottest", "realtime"):
            continue
        label = meta.get("name") or key
        title = meta.get("title") or ""
        column = meta.get("column") or "china"
        item = {
            "id": key,
            "name": label,
            "title": title,
            "label": label + ((" · " + title) if title else ""),
            "column": column,
            "column_label": NEWSNOW_COLUMN_LABELS.get(column, column),
            "home": meta.get("home") or "",
            "disabled": bool(meta.get("disable")),
            "disable_reason": meta.get("disable") or "",
            "redirect": meta.get("redirect") or "",
            "icon_url": "/newsnow-icons/%s.png" % key.split("-")[0],
            "interval": meta.get("interval") or 0,
        }
        result.append(item)

    result.sort(key=lambda x: (
        {"china": 0, "tech": 1, "finance": 2, "sports": 3, "world": 4}.get(x["column"], 9),
        x["name"],
        x["id"],
    ))
    return result


def _newsnow_source_map():
    return {item["id"]: item for item in _load_newsnow_sources()}


def hotspot_source_label(platform):
    if not platform:
        return "热搜"
    platform = str(platform)
    if platform.startswith("newsnow:"):
        source_id = platform.split(":", 1)[1]
        source = _newsnow_source_map().get(source_id)
        if source:
            return source.get("label") or source.get("name") or source_id
    return {
        "weibo": "微博热搜",
        "zhihu": "知乎热榜",
    }.get(platform, platform)


def _normalize_newsnow_heat(item, rank):
    extra = item.get("extra") if isinstance(item.get("extra"), dict) else {}
    candidates = [
        extra.get("info"),
        extra.get("hover"),
        item.get("hot"),
        item.get("heat"),
        item.get("views"),
    ]
    for value in candidates:
        text = str(value or "")
        m = re.search(r"(\d+(?:\.\d+)?)\s*([万亿kKmM]?)", text.replace(",", ""))
        if not m:
            continue
        number = float(m.group(1))
        unit = m.group(2).lower()
        if unit == "万":
            number *= 10000
        elif unit == "亿":
            number *= 100000000
        elif unit in ("k",):
            number *= 1000
        elif unit in ("m",):
            number *= 1000000
        return int(number)
    return max(0, 1000 - rank)


def _newsnow_api_get_from_base(base, source_id, latest=True):
    base = base.rstrip("/")
    url = "%s/api/s?id=%s&latest=%s" % (
        base,
        urllib.parse.quote(source_id),
        "true" if latest else "false",
    )
    if _is_local_newsnow_base(base):
        headers = {"User-Agent": "media-publisher/1.0 (+localhost)"}
        timeout = 18
    else:
        # 公共实例（如 newsnow.busiyi.world）会用 WAF 拦截非浏览器 UA，
        # 必须携带浏览器化请求头，否则返回 403 Forbidden。
        headers = {
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/124.0.0.0 Safari/537.36"),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": base + "/",
            "Origin": base,
        }
        timeout = 12
    resp = requests.get(url, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp.json() or {}


def _is_local_newsnow_base(base):
    return bool(re.search(r"^https?://(?:127\.0\.0\.1|localhost):5173\b", str(base or "")))


# ── NewsNow 子进程：Node 版本 + 代理 ─────────────────────────────────────────
# 两个坑要一起处理，否则「有几个热榜源一直是坏的」：
#   1. PATH 上的 node 可能是 v24，而 newsnow 的原生模块 better-sqlite3 是给 v22 编的
#      → NODE_MODULE_VERSION 不匹配 → 数据库建不起来 → 每个源都退化成现抓（慢、易超时）。
#   2. Node 的 fetch 默认**不读 Windows 系统代理**（Clash 常只开「系统代理」）
#      → 被墙的站（news.ycombinator / tiktok…）直连超时 → 那几个源永远 500。
# 做法：挑一个能加载 better-sqlite3 的 node；把系统代理显式喂进子进程环境并开
# NODE_USE_ENV_PROXY=1。（hotlist 的 newsnow_client.py 有同一份逻辑，两边保持一致。）
_NN_NODE = {"path": None}


def _nn_node_candidates():
    import shutil
    out = []
    cand = (os.environ.get("HOTLIST_NODE") or "").strip()
    if cand:
        out.append(cand)
    found = shutil.which("node")
    if found:
        out.append(found)
    out += [
        r"D:\nodejs\node.exe",
        r"C:\Program Files\nodejs\node.exe",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "nodejs", "node.exe"),
    ]
    base = os.path.join(os.path.expanduser("~"), ".workbuddy", "binaries", "node", "versions")
    if os.path.isdir(base):
        for d in sorted(os.listdir(base), reverse=True):
            p = os.path.join(base, d, "node.exe")
            if os.path.isfile(p):
                out.append(p)
    seen, res = set(), []
    for p in out:
        if p and p not in seen and os.path.isfile(p):
            seen.add(p)
            res.append(p)
    return res


def _nn_node_loads_sqlite(node, newsnow_dir):
    """这个 node 能否加载 newsnow 的 better-sqlite3（原生模块 ABI 要匹配）。"""
    mod = os.path.join(newsnow_dir, "node_modules", "better-sqlite3",
                       "build", "Release", "better_sqlite3.node")
    if not os.path.isfile(mod):
        return True
    code = "try{process.dlopen({exports:{}},process.argv[1])}catch(e){process.exit(3)}"
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        r = subprocess.run([node, "-e", code, mod], capture_output=True,
                           timeout=20, creationflags=flags)
        return r.returncode == 0
    except Exception:
        return False


def _nn_pick_node(newsnow_dir):
    if _NN_NODE["path"] and os.path.isfile(_NN_NODE["path"]):
        return _NN_NODE["path"]
    cands = _nn_node_candidates()
    if not cands:
        return "node"
    chosen = next((n for n in cands if _nn_node_loads_sqlite(n, newsnow_dir)), cands[0])
    _NN_NODE["path"] = chosen
    return chosen


def _nn_system_proxy():
    """读 Windows「系统代理」（Clash 等）；Node 默认不读它，必须显式喂给子进程。"""
    if os.name != "nt":
        return (os.environ.get("HOTLIST_NEWSNOW_PROXY") or "").strip()
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        try:
            if not int(winreg.QueryValueEx(key, "ProxyEnable")[0]):
                return ""
        except OSError:
            return ""
        raw = str(winreg.QueryValueEx(key, "ProxyServer")[0] or "").strip()
    except Exception:
        return ""
    if not raw:
        return ""
    if "=" in raw:          # 形如 http=127.0.0.1:7890;https=127.0.0.1:7891
        pairs = dict(p.split("=", 1) for p in raw.split(";") if "=" in p)
        raw = (pairs.get("https") or pairs.get("http") or "").strip()
    if not raw:
        return ""
    return raw if "://" in raw else "http://" + raw


def _nn_proxy_bypass():
    """系统代理的「例外」列表 → NO_PROXY（照搬用户自己的意图，只挑真域名）。"""
    out = ["127.0.0.1", "localhost", "::1"]
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        raw = str(winreg.QueryValueEx(key, "ProxyOverride")[0] or "")
    except Exception:
        return out
    for item in raw.split(";"):
        item = item.strip().lstrip("*").strip()
        if not item or item == "<local>":
            continue
        if re.fullmatch(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+", item):
            out.append(item)
    return out


def _nn_child_env():
    """NewsNow 子进程环境：把系统代理显式喂进去 + 开 NODE_USE_ENV_PROXY=1。

    注意**不能像以前那样把 `*_PROXY` 剥掉** —— 剥掉等于让 Node 直连，
    被墙的源就全废了（实测 HN / V2EX / TikTok 都是这么坏的）。
    """
    env = dict(os.environ)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
              "http_proxy", "https_proxy", "all_proxy"):
        env.pop(k, None)
    proxy = (os.environ.get("HOTLIST_NEWSNOW_PROXY") or "").strip() or _nn_system_proxy()
    if proxy:
        if "://" not in proxy:
            proxy = "http://" + proxy
        env["HTTP_PROXY"] = env["HTTPS_PROXY"] = proxy
        env["http_proxy"] = env["https_proxy"] = proxy
        env["NODE_USE_ENV_PROXY"] = "1"
    env["NO_PROXY"] = env["no_proxy"] = ",".join(_nn_proxy_bypass())
    return env


def _find_vite_launcher(newsnow_dir):
    """定位 Vite 启动器。

    pnpm 在 Windows 下 node_modules/.bin/vite.CMD 可能引用失效的
    node_modules/vite/bin/vite.js（依赖软链接失效时），直接运行会立即
    崩溃退出（Cannot find module vite.js）。因此优先定位真实存在的
    vite.js 并用 node 运行，仅在都找不到时才回退到 .bin shim。
    """
    node_modules = os.path.join(newsnow_dir, "node_modules")
    # 用「能加载 better-sqlite3 的那个 node」，不要裸 "node"（PATH 上可能是大版本）
    node_bin = _nn_pick_node(newsnow_dir)

    # 1) 常规路径：node_modules/vite/bin/vite.js（软链接有效时可直接命中）
    direct_js = os.path.join(node_modules, "vite", "bin", "vite.js")
    if os.path.isfile(direct_js):
        return [node_bin, direct_js]

    # 2) pnpm 展开目录：.pnpm/vite@x.y.z_*/node_modules/vite/bin/vite.js
    pnpm_root = os.path.join(node_modules, ".pnpm")
    if os.path.isdir(pnpm_root):
        for entry in sorted((e for e in os.listdir(pnpm_root) if e.startswith("vite@")), reverse=True):
            js = os.path.join(pnpm_root, entry, "node_modules", "vite", "bin", "vite.js")
            if os.path.isfile(js):
                return [node_bin, js]

    # 3) 兜底：.bin shim（可能失效，仅当上面都找不到时尝试）
    bin_dir = os.path.join(node_modules, ".bin")
    if os.name == "nt":
        for cand in ("vite.CMD", "vite.cmd", "vite.exe"):
            p = os.path.join(bin_dir, cand)
            if os.path.isfile(p):
                return [p]
        return None
    p = os.path.join(bin_dir, "vite")
    return [p] if os.path.isfile(p) else None


def _newsnow_health_ok(timeout=1.0):
    """快速探测本地 NewsNow API 是否可用。"""
    try:
        requests.get(NEWSNOW_API_BASE.rstrip("/") + "/api/latest", timeout=timeout)
        return True
    except Exception:
        return False


def _spawn_newsnow_process():
    """拉起 Vite dev server 进程（调用方需持有 _newsnow_lock）。"""
    global _newsnow_process
    # pnpm 在 Windows 下生成的 .bin/vite 是 POSIX 脚本，无法直接 CreateProcess；
    # 优先使用 pnpm 同步生成的 .cmd shim，否则回退到 node + vite.js 方式。
    launcher = _find_vite_launcher(NEWSNOW_DIR)
    if not launcher:
        raise RuntimeError("找不到 NewsNow 启动器（vite.cmd / vite.js）")
    cmd = launcher + ["dev", "--host", "127.0.0.1", "--port", "5173"]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    _newsnow_process = subprocess.Popen(
        cmd,
        cwd=NEWSNOW_DIR,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=_nn_child_env(),          # 带上系统代理，否则被墙的源全部超时
        creationflags=creationflags,
    )
    app_log("info", "newsnow.local_server_started", pid=_newsnow_process.pid, url=NEWSNOW_API_BASE)


def ensure_local_newsnow_server(wait_seconds=None, warmup=False):
    """确保 NewsNow 本地 API 可用；未启动时自动拉起 Vite dev server。

    参数:
        wait_seconds: 本次调用等待服务就绪的上限秒数。None 时按 warmup 取默认值：
            预热(warmup=True) 用较长的冷启动超时，普通请求用较短等待以便快速回退远程。
        warmup: 是否为后台预热调用。

    返回:
        bool，本地服务就绪返回 True；非本地 base 直接返回 False。

    异常:
        请求路径下若在等待上限内仍未就绪则抛出 RuntimeError，由上层回退到远程实例。
    """
    global _newsnow_ready_until, _newsnow_unavailable_until
    if not _is_local_newsnow_base(NEWSNOW_API_BASE):
        return False

    now = time.time()
    # 就绪缓存命中：跳过 HTTP 探测，显著降低 batch 并发下的开销
    if _newsnow_ready_until > now:
        return True
    if _newsnow_health_ok(1.0):
        _newsnow_ready_until = time.time() + NEWSNOW_READY_CACHE_SECONDS
        _newsnow_unavailable_until = 0.0
        return True

    # 冷却期内（本地启动已知失败）：请求路径快速失败，直接回退远程，避免白等。
    # 预热线程忽略冷却，负责后续重试拉起。
    if not warmup and _newsnow_unavailable_until > now:
        raise RuntimeError("NewsNow 本地服务暂不可用（启动失败冷却中），已回退远程")

    if wait_seconds is None:
        wait_seconds = NEWSNOW_LOCAL_STARTUP_TIMEOUT if warmup else NEWSNOW_REQUEST_WAIT_SECONDS

    # 快速临界区：保证进程只被拉起一次，避免并发请求重复 spawn 多个 Vite。
    with _newsnow_lock:
        if not (_newsnow_process and _newsnow_process.poll() is None):
            if not _newsnow_health_ok(0.8):  # 双重检查，可能已被其它线程拉起
                _spawn_newsnow_process()

    # 在锁外轮询就绪，避免各线程互相阻塞。请求线程等待上限较短，
    # 超时即抛错让上层回退远程；后台预热线程用较长超时完成冷启动。
    deadline = time.time() + max(1.0, wait_seconds)
    while time.time() < deadline:
        if _newsnow_health_ok(1.5):
            _newsnow_ready_until = time.time() + NEWSNOW_READY_CACHE_SECONDS
            _newsnow_unavailable_until = 0.0
            return True
        time.sleep(0.8)
    # 启动超时：进入冷却期，避免后续请求持续白等本地服务
    _newsnow_unavailable_until = time.time() + NEWSNOW_UNAVAILABLE_COOLDOWN
    raise RuntimeError("NewsNow 本地服务尚未就绪（正在后台启动，请稍后重试）")


_newsnow_sources_warmup_started = False

def start_newsnow_sources_warmup(batch_size=5, interval=0.8):
    """服务启动后分批次预热所有热榜源到内存缓存。

    先确保本地 NewsNow 服务就绪，再按 batch_size 并发拉取各源热榜写入
    NEWSNOW_HOT_CACHE，批间暂停 interval 秒，避免一次性并发打爆上游。
    缓存 TTL 由 NEWSNOW_CACHE_TTL_SECONDS（默认 12h）控制。
    """
    global _newsnow_sources_warmup_started
    if _newsnow_sources_warmup_started:
        return
    _newsnow_sources_warmup_started = True

    def _worker():
        try:
            ensure_local_newsnow_server(warmup=True)
        except Exception as exc:
            app_log("warn", "newsnow.sources_warmup_skip", error=str(exc))
            return
        sources = [s for s in _load_newsnow_sources() if not s.get("disabled")]
        total = len(sources)
        done = 0
        for i in range(0, total, batch_size):
            batch = sources[i:i + batch_size]
            threads = []
            def _fetch(sid):
                try:
                    fetch_newsnow_hot_items(sid, limit=30)
                except Exception:
                    pass
            for s in batch:
                t = threading.Thread(target=_fetch, args=(s["id"],), daemon=True)
                t.start()
                threads.append(t)
            for t in threads:
                t.join()
            done += len(batch)
            app_log("info", "newsnow.sources_warmup_progress", done=done, total=total)
            if i + batch_size < total:
                time.sleep(interval)
        app_log("info", "newsnow.sources_warmup_done", count=total)

    threading.Thread(target=_worker, daemon=True, name="newsnow-sources-warmup").start()


def start_newsnow_warmup():
    """媒体后端启动后在后台预热 NewsNow 本地服务，避免首次点击热点挖掘冷启动阻塞。"""
    global _newsnow_warmup_started
    if _newsnow_warmup_started or not _is_local_newsnow_base(NEWSNOW_API_BASE):
        return
    _newsnow_warmup_started = True

    def _worker():
        try:
            ensure_local_newsnow_server(warmup=True)
            app_log("info", "newsnow.warmup_ready", url=NEWSNOW_API_BASE)
        except Exception as exc:
            app_log("warn", "newsnow.warmup_failed", error=str(exc))

    threading.Thread(target=_worker, daemon=True, name="newsnow-warmup").start()


def _newsnow_api_get(source_id, latest=True):
    errors = []
    bases = [NEWSNOW_API_BASE]
    if NEWSNOW_FALLBACK_API_BASE and NEWSNOW_FALLBACK_API_BASE not in bases:
        bases.append(NEWSNOW_FALLBACK_API_BASE)
    for base in bases:
        try:
            if _is_local_newsnow_base(base):
                ensure_local_newsnow_server()
            payload = _newsnow_api_get_from_base(base, source_id, latest=latest)
            payload["_api_base"] = base
            return payload
        except Exception as exc:
            errors.append("%s -> %s" % (base, exc))
            app_log("warn", "newsnow.api_try_failed", base=base, source=source_id, error=str(exc))
    raise RuntimeError("NewsNow API 不可用，请先启动 media/newsnow；" + "；".join(errors))


def fetch_newsnow_hot_items(source_id, limit=30, latest=True, force=False, ttl=None):
    """从 NewsNow API 获取某个热榜源。

    ttl: 缓存有效期（秒）。默认 None 时沿用全局 NEWSNOW_CACHE_TTL_SECONDS
    （热点 tab 默认 12h）；discovery 等需要新鲜数据的调用可显式传短 ttl
    （如 180）与之解耦，互不覆盖对方的缓存。
    """
    sources = _newsnow_source_map()
    source = sources.get(source_id)
    if not source:
        raise ValueError("未知热榜源: " + str(source_id))
    if source.get("disabled"):
        raise ValueError("该热榜源当前被 NewsNow 标记为不可用: " + source.get("label", source_id))

    ttl = NEWSNOW_CACHE_TTL_SECONDS if ttl is None else int(ttl)
    limit = max(1, min(50, int(limit or 30)))
    cache_key = (source_id, limit)
    cached = NEWSNOW_HOT_CACHE.get(cache_key)
    now = time.time()
    if not force and cached and now - cached.get("ts", 0) < ttl:
        return cached["data"]

    # ── 失败熔断 ────────────────────────────────────────────────────────────
    # 冷却期内直接快速失败，不再把线程耗在注定失败的请求上。
    # 起因：tiktok 等源会依次尝试本地实例与公共实例，每次要空转约 5.5s 才报错，
    # 而前端每几秒就轮询一次，等于持续空耗。force=True（用户显式刷新）跳过熔断。
    if not force:
        _fail = NEWSNOW_FAIL_CACHE.get(source_id)
        if _fail and now - _fail.get("ts", 0) < NEWSNOW_FAIL_COOLDOWN_SECONDS:
            _left = int(NEWSNOW_FAIL_COOLDOWN_SECONDS - (now - _fail.get("ts", 0)))
            raise ValueError("热榜源「%s」近期连续失败，已熔断（%d 秒后重试）：%s"
                             % (source.get("label") or source_id, _left, _fail.get("error")))

    try:
        payload = _newsnow_api_get(source_id, latest=latest)
    except Exception as exc:
        NEWSNOW_FAIL_CACHE[source_id] = {"ts": now, "error": str(exc)}
        raise
    NEWSNOW_FAIL_CACHE.pop(source_id, None)      # 成功即清除熔断记录

    raw_items = payload.get("items") or []
    normalized = []
    for idx, item in enumerate(raw_items[:limit], 1):
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        extra = item.get("extra") if isinstance(item.get("extra"), dict) else {}
        normalized.append({
            "id": "%s:%s" % (source_id, item.get("id") or idx),
            "source_id": source_id,
            "source_label": source.get("label"),
            "platform": source.get("name") or source_id,
            "rank": idx,
            "title": title,
            "url": item.get("url") or item.get("mobileUrl") or source.get("home") or "",
            "heat_score": _normalize_newsnow_heat(item, idx),
            "info": extra.get("info") or extra.get("hover") or "",
            "pub_date": item.get("pubDate") or extra.get("date") or "",
            "updated_time": payload.get("updatedTime"),
            "status": payload.get("status"),
        })

    data = {
        "source": source,
        "items": normalized,
        "updated_time": payload.get("updatedTime"),
        "status": payload.get("status") or "success",
        "api_base": payload.get("_api_base") or NEWSNOW_API_BASE,
    }
    NEWSNOW_HOT_CACHE[cache_key] = {"ts": now, "data": data}
    return data


@app.route("/newsnow-icons/<path:filename>")
def serve_newsnow_icon(filename):
    """平台图标。

    说明:
        必须显式给 max_age。Flask 默认 SEND_FILE_MAX_AGE_DEFAULT=None 时会发
        `Cache-Control: no-cache`，浏览器每次切到账号管理都要把十几张图标全部重新校验一遍，
        实测虽然单张只要 3~24ms，但十九张串起来每次切 tab 都重来，看着就是「图标加载很慢」。
        图标是按文件名固定的静态资源，缓存一周没有风险；换图就改文件名。
    """
    return send_from_directory(NEWSNOW_ICON_DIR, filename, max_age=604800)


@app.route("/api/newsnow/sources", methods=["GET"])
def list_newsnow_sources_api():
    sources = _load_newsnow_sources()
    return jsonify({
        "items": sources,
        "count": len(sources),
        "api_base": NEWSNOW_API_BASE,
    })


@app.route("/api/newsnow/hot", methods=["GET"])
def list_newsnow_hot_api():
    source_id = request.args.get("source") or "weibo"
    limit = int(request.args.get("limit", 30))
    force = request.args.get("force") in ("1", "true", "True")
    try:
        return jsonify(fetch_newsnow_hot_items(source_id, limit=limit, force=force))
    except Exception as exc:
        app_log("error", "newsnow.hot_fetch_failed", source=source_id, error=str(exc))
        # 降级：上游挂了但本地还留着上次成功的缓存时，返回旧数据并标记 stale，
        # 好过直接 500 让热点 tab 白屏。前端不认识 stale 字段也不受影响（纯增量）。
        # 注意 limit 必须按 fetch 内部同样的规则收敛，否则 cache_key 对不上。
        _limit = max(1, min(50, int(limit or 30)))
        _cached = NEWSNOW_HOT_CACHE.get((source_id, _limit))
        if _cached:
            _data = dict(_cached["data"])
            _data["stale"] = True
            _data["stale_age_seconds"] = int(time.time() - _cached.get("ts", 0))
            _data["stale_reason"] = str(exc)
            return jsonify(_data)
        return jsonify({"detail": "获取 NewsNow 热榜失败: " + str(exc)}), 500


@app.route("/api/newsnow/hot/batch", methods=["GET"])
def list_newsnow_hot_batch_api():
    """并发拉取多个热榜源并按热度合并排序，去重。

    参数：
        sources: 逗号分隔的源 id 列表，例如 weibo,zhihu,baidu
        limit: 每个源拉取条数，默认 30
        keyword: 可选关键词，按标题包含过滤（不区分大小写）
        sort: 排序方式，heat=按热度倒序（默认），rank=按各源原 rank 升序
    """
    raw_sources = (request.args.get("sources") or "").strip()
    if not raw_sources:
        return jsonify({"detail": "sources 参数不能为空"}), 400
    source_ids = [s.strip() for s in raw_sources.split(",") if s.strip()]
    if not source_ids:
        return jsonify({"detail": "sources 参数不能为空"}), 400
    limit = max(1, min(50, int(request.args.get("limit", 30))))
    keyword = (request.args.get("keyword") or "").strip().lower()
    sort_mode = (request.args.get("sort") or "heat").strip()
    force = request.args.get("force") in ("1", "true", "True")

    results = {}
    errors = {}

    def _worker(sid):
        try:
            results[sid] = fetch_newsnow_hot_items(sid, limit=limit, force=force)
        except Exception as exc:
            errors[sid] = str(exc)

    threads = []
    for sid in source_ids:
        t = threading.Thread(target=_worker, args=(sid,))
        t.start()
        threads.append(t)
    for t in threads:
        t.join(timeout=15)

    merged = []
    seen_titles = set()

    def _norm_title(t):
        return re.sub(r"\s+", "", str(t or "")).lower()

    for sid in source_ids:
        payload = results.get(sid)
        if not payload:
            continue
        for item in payload.get("items", []):
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            if keyword and keyword not in title.lower():
                continue
            title_key = _norm_title(title)
            if title_key in seen_titles:
                continue
            seen_titles.add(title_key)
            merged.append(item)

    if sort_mode == "rank":
        merged.sort(key=lambda x: (x.get("rank") or 999, -(x.get("heat_score") or 0)))
    else:
        merged.sort(key=lambda x: -(x.get("heat_score") or 0))

    return jsonify({
        "items": merged,
        "count": len(merged),
        "sources_requested": source_ids,
        "sources_ok": [s for s in source_ids if s in results],
        "sources_failed": [s for s in source_ids if s in errors],
        "errors": errors,
        "sort": sort_mode,
        "keyword": keyword,
    })


@app.route("/api/newsnow/import", methods=["POST"])
def import_newsnow_hotspot_api():
    data = request.get_json() or {}
    title = str(data.get("title") or "").strip()
    if not title:
        return jsonify({"detail": "标题不能为空"}), 400
    source_id = str(data.get("source_id") or data.get("platform") or "newsnow").strip()
    source_label = str(data.get("source_label") or source_id).strip()
    try:
        heat_score = int(data.get("heat_score") or 0)
    except Exception:
        heat_score = 0
    url = str(data.get("url") or "").strip()
    platform = "newsnow:" + source_id
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM hotspots WHERE title=? AND platform=? ORDER BY id DESC LIMIT 1",
            (title, platform),
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE hotspots SET heat_score=?, url=?, fetched_at=datetime('now','localtime') WHERE id=?",
                (heat_score, url, row["id"]),
            )
            row = conn.execute("SELECT * FROM hotspots WHERE id=?", (row["id"],)).fetchone()
        else:
            cur = conn.execute(
                "INSERT INTO hotspots (title, platform, heat_score, url) VALUES (?,?,?,?)",
                (title, platform, heat_score, url),
            )
            row = conn.execute("SELECT * FROM hotspots WHERE id=?", (cur.lastrowid,)).fetchone()
        conn.commit()
    item = row_to_dict(row)
    item["platform_label"] = source_label
    return jsonify({"ok": True, "hotspot": item})


@app.route("/api/hotspots", methods=["GET"])
def list_hotspots():
    platform = request.args.get("platform", "")
    limit    = int(request.args.get("limit", 50))
    # sources: 逗号分隔的 newsnow 源 id（也接受 newsnow:xxx 写法）。
    # 定时任务「偏好话题」候选池要用它——任务勾了热榜源，候选池就得同一口径，
    # 否则用户看到能勾的话题，真正成稿时根本轮不到。
    raw_sources = request.args.get("sources") or ""
    sources = []
    for s in raw_sources.split(","):
        s = s.strip()
        if not s:
            continue
        if not s.startswith("newsnow:"):
            s = "newsnow:" + s
        if s not in sources:
            sources.append(s)
    where, params = [], []
    if platform:
        where.append("platform=?")
        params.append(platform)
    if sources:
        where.append("platform IN (%s)" % ",".join("?" * len(sources)))
        params.extend(sources)
    sql = "SELECT * FROM hotspots"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY fetched_at DESC LIMIT ?"
    params.append(limit)
    with get_db() as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()
    return jsonify(rows_to_list(rows))


def _fetch_weibo_alapi():
    """
    通过 alapi 获取微博热搜榜。

    参数:
        无。

    返回值:
        list[dict]，每条热点包含 title、platform、heat_score、url 字段。

    异常:
        本函数捕获所有异常并返回空列表，不向外抛出。
    """
    try:
        resp = requests.post(
            "https://v3.alapi.cn/api/new/wbtop",
            json={"token": ALAPI_TOKEN, "num": "50"},
            headers={"Content-Type": "application/json"},
            timeout=10,
        )
        payload = resp.json() or {}
        if payload.get("code") != 200:
            print("[alapi-weibo] 失败:", payload.get("msg"))
            return []
        items = payload.get("data") or []
        result = []
        for it in items:
            title = it.get("hot_word") or it.get("title") or it.get("word")
            if not title:
                continue
            try:
                heat = int(it.get("hot") or it.get("hot_value") or 0)
            except Exception:
                heat = 0
            url = it.get("url") or ("https://s.weibo.com/weibo?q=" + str(title))
            result.append({
                "title":      title,
                "platform":   "weibo",
                "heat_score": heat,
                "url":        url,
            })
        return result
    except Exception as exc:
        print("[alapi-weibo] 抓取失败:", exc)
        return []


def _fetch_weibo():
    try:
        resp = requests.get(
            "https://weibo.com/ajax/side/hotSearch",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0"},
            timeout=10
        )
        items = resp.json().get("data", {}).get("realtime", [])
        return [
            {
                "title":      item.get("note") or item.get("word", ""),
                "platform":   "weibo",
                "heat_score": item.get("num", 0),
                "url":        "https://s.weibo.com/weibo?q=" + item.get("word", ""),
            }
            for item in items[:20]
            if item.get("note") or item.get("word")
        ]
    except Exception as e:
        print("[weibo] 抓取失败:", e)
        return []


def _fetch_zhihu():
    try:
        resp = requests.get(
            "https://www.zhihu.com/api/v3/feed/topstory/hot-lists/total?limit=20",
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0",
                "x-api-version": "3.0.91",
            },
            timeout=10
        )
        items = resp.json().get("data", [])
        return [
            {
                "title":      item.get("target", {}).get("title", ""),
                "platform":   "zhihu",
                "heat_score": 0,
                "url":        "https://www.zhihu.com/question/" + str(item.get("target", {}).get("id", "")),
            }
            for item in items
            if item.get("target", {}).get("title")
        ]
    except Exception as e:
        print("[zhihu] 抓取失败:", e)
        return []


def _do_fetch_hotspots():
    weibo = _fetch_weibo_alapi() or _fetch_weibo()
    all_items = weibo + _fetch_zhihu()
    with get_db() as conn:
        for item in all_items:
            conn.execute(
                "INSERT INTO hotspots (title, platform, heat_score, url) VALUES (?,?,?,?)",
                (item["title"], item["platform"], item["heat_score"], item["url"])
            )
        conn.commit()
    print("[热点] 抓取完成，共", len(all_items), "条")


@app.route("/api/logs", methods=["GET"])
def list_app_logs():
    """
    返回内存中的应用日志（环形缓冲区），支持增量拉取。

    参数:
        since: int，可选 query 参数，仅返回 id > since 的日志条目。
        limit: int，可选，最多返回条数（默认 200）。

    返回值:
        Flask JSON 响应，包含 logs 列表与 last_id。

    异常:
        本接口不向外抛出异常。
    """
    try:
        since = int(request.args.get("since", 0))
    except Exception:
        since = 0
    try:
        limit = max(1, min(500, int(request.args.get("limit", 200))))
    except Exception:
        limit = 200
    with _app_log_lock:
        items = [e for e in _app_log_buffer if e["id"] > since]
        items = items[-limit:]
        last_id = _app_log_buffer[-1]["id"] if _app_log_buffer else 0
    return jsonify({"logs": items, "last_id": last_id})


@app.route("/api/system/status", methods=["GET"])
def system_status():
    """
    返回当前系统的运行配置状态，便于前端展示模型与数据源信息。

    参数:
        无。

    返回值:
        Flask JSON 响应，包含 model（GLM 模型）、glm_concurrency、hotspot_sources、qps 等字段。

    异常:
        本接口不向外抛出异常。
    """
    return jsonify({
        "model": {
            "provider": GLM_PROVIDER,
            "current": GLM_DEFAULT_MODEL,
            "fallback": GLM_FALLBACK_MODEL,
            "api_url": GLM_API_URL,
            "api_key_configured": bool(GLM_API_KEY),
            "available": [m for m in [GLM_FALLBACK_MODEL, GLM_DEFAULT_MODEL] if m],
            "concurrency_limit": GLM_CONCURRENCY_LIMIT,
        },
	        "hotspot_sources": [
	            {"key": "weibo", "label": "微博热搜", "provider": "alapi", "endpoint": "https://v3.alapi.cn/api/new/wbtop"},
	            {"key": "zhihu", "label": "知乎热榜", "provider": "zhihu.com"},
	            {"key": "newsnow", "label": "NewsNow 热榜数据", "provider": "media/newsnow", "endpoint": NEWSNOW_API_BASE},
        ],
        "post_qps_limit": POST_QPS_LIMIT,
        "default_risk_level": DEFAULT_RISK_LEVEL,
        "publish_config": serialize_publish_config(),
    })


@app.route("/api/settings", methods=["GET"])
def get_settings_api():
    """返回配置中心当前生效配置。"""
    return jsonify({
        "settings": sanitize_settings({
            "publish": {
                "post_qps_limit": POST_QPS_LIMIT,
                "default_risk_level": DEFAULT_RISK_LEVEL,
            },
            "model": {
                "provider": GLM_PROVIDER,
                "api_key": GLM_API_KEY,
                "api_url": GLM_API_URL,
                "current": GLM_DEFAULT_MODEL,
                "fallback": GLM_FALLBACK_MODEL,
                "concurrency_limit": GLM_CONCURRENCY_LIMIT,
            },
            "risk_profiles": serialize_risk_profiles(),
            "publish_config": serialize_publish_config(),
            "style_profiles": serialize_style_profiles(),
            "style_presets": serialize_style_presets(),
            "active_style_preset": serialize_active_style_preset(),
        }),
        "risk_labels": {
            "aggressive": "激进",
            "balanced": "均衡",
            "safe": "高安全",
        },
    })


@app.route("/api/settings", methods=["PUT"])
def update_settings_api():
    """保存配置中心配置，并立即应用到当前运行进程。"""
    data = request.get_json() or {}
    try:
        settings = save_settings(data.get("settings") or data)
        return jsonify({"ok": True, "settings": settings})
    except Exception as exc:
        app_log("error", "settings.save_failed", error=str(exc))
        return jsonify({"detail": "保存配置失败: " + str(exc)}), 400


@app.route("/api/settings/model/test", methods=["POST"])
def test_model_config_api():
    """测试模型配置：用指定的 model/api_key/api_url 发送一条简短对话，返回模型回复。

    请求体支持字段（均可选，缺省时用当前生效配置）：
      model: str      模型名称，例如 GLM-4-Flash-250414
      api_key: str    API Key
      api_url: str    API 地址
      prompt: str     自定义测试提示词，默认"请用一句话介绍你自己"
    返回: {ok, reply, model, elapsed_ms}
    """
    data = request.get_json() or {}
    model_name = str(data.get("model") or "").strip() or GLM_DEFAULT_MODEL
    api_key = str(data.get("api_key") or "").strip() or GLM_API_KEY
    api_url = str(data.get("api_url") or "").strip() or GLM_API_URL
    prompt = str(data.get("prompt") or "请用一句话介绍你自己").strip()[:200]

    payload = {
        "model": model_name,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.5,
        "max_tokens": 200,
    }
    headers = {
        "Authorization": "Bearer " + api_key,
        "Content-Type": "application/json",
    }
    import time as _time
    t0 = _time.time()
    try:
        resp = requests.post(api_url, json=payload, headers=headers, timeout=30)
    except Exception as exc:
        app_log("warn", "settings.model_test_exception", model=model_name, error=str(exc)[:200])
        return jsonify({"ok": False, "error": "请求异常: " + str(exc)[:200], "model": model_name}), 200
    elapsed_ms = int((_time.time() - t0) * 1000)
    if resp.status_code != 200:
        return jsonify({"ok": False, "error": "HTTP " + str(resp.status_code) + ": " + resp.text[:200], "model": model_name, "elapsed_ms": elapsed_ms}), 200
    try:
        rdata = resp.json()
    except Exception as exc:
        return jsonify({"ok": False, "error": "响应非 JSON: " + str(exc)[:100], "model": model_name, "elapsed_ms": elapsed_ms}), 200
    if rdata.get("error"):
        return jsonify({"ok": False, "error": "API 错误: " + json.dumps(rdata["error"], ensure_ascii=False)[:200], "model": model_name, "elapsed_ms": elapsed_ms}), 200
    choices = rdata.get("choices") or []
    reply = (choices[0].get("message") if choices else {}) or {}
    content = str(reply.get("content") or "").strip()
    app_log("info", "settings.model_test_ok", model=model_name, elapsed_ms=elapsed_ms, reply_len=len(content))
    return jsonify({"ok": True, "reply": content[:500], "model": model_name, "elapsed_ms": elapsed_ms})


GLM_RESOURCE_PACKAGE_URL = "https://open.bigmodel.cn/finance-center/resource-package/package-mgmt?tab=my"


def _ensure_chrome_for_glm_usage():
    """确保 Chrome 9222（持久化 profile）已启动，返回 (page_finder, error)。
    已启动则复用，未启动则 open_in_chrome 启动（首次需用户登录智谱）。"""
    try:
        wait_for_chrome_debug_port(timeout=2)
        return {"ok": True, "started_now": False}
    except Exception:
        pass
    try:
        open_in_chrome(GLM_RESOURCE_PACKAGE_URL)
        return {"ok": True, "started_now": True}
    except Exception as exc:
        return {"ok": False, "error": "启动 Chrome 失败: " + str(exc)[:200]}


def _extract_glm_usage_from_page(page):
    """在已导航到资源包页的 page 上执行 JS，提取余量信息。"""
    expression = (
        "(function(){"
        "var info={url:location.href,title:document.title,logged_in:true,packages:[],cards:[],raw_text:''};"
        "var href=location.href||'';"
        "var bodyText=(document.body&&document.body.innerText)||'';"
        "if(/login|passport|\\/login|sign-in/i.test(href)||/请登录|扫码登录|登录智谱|未登录|请使用账号登录/.test(bodyText.slice(0,800))){"
        "info.logged_in=false;info.raw_text=bodyText.slice(0,1500);return info;"
        "}"
        "var tables=document.querySelectorAll('table');"
        "for(var i=0;i<Math.min(tables.length,5);i++){"
        "var rows=tables[i].querySelectorAll('tr');"
        "for(var j=0;j<Math.min(rows.length,50);j++){"
        "var cells=Array.prototype.slice.call(rows[j].querySelectorAll('th,td')).map(function(c){return (c.innerText||'').trim();}).filter(function(x){return !!x;});"
        "if(cells.length){info.packages.push(cells);}"
        "}"
        "}"
        "var sel='[class*=\"package\"],[class*=\"resource\"],[class*=\"balance\"],[class*=\"quota\"],[class*=\"剩余\"],[class*=\"余量\"]';"
        "var nodes=document.querySelectorAll(sel);"
        "for(var k=0;k<Math.min(nodes.length,40);k++){"
        "var t=(nodes[k].innerText||'').trim();"
        "if(t.length>5&&t.length<600&&!nodes[k].querySelector(sel)){info.cards.push(t);}"
        "}"
        "info.raw_text=bodyText.slice(0,3000);"
        "return info;"
        "})()"
    )
    resp = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": expression,
        "returnByValue": True,
        "awaitPromise": True,
    }, timeout=15)
    val = ((resp.get("result") or {}).get("result") or {}).get("value")
    if not isinstance(val, dict):
        return {"logged_in": True, "packages": [], "cards": [], "raw_text": "", "title": "", "url": ""}
    return val


@app.route("/api/settings/model/usage", methods=["GET", "POST"])
def fetch_glm_model_usage_api():
    """抓取智谱开放平台资源包余量页面，返回当前账户的资源包使用情况。
    需要用户先在持久化 Chrome profile（端口 9222）中登录智谱。"""
    chrome_status = _ensure_chrome_for_glm_usage()
    if not chrome_status.get("ok"):
        return jsonify({"ok": False, "needs_login": False, "error": chrome_status.get("error")}), 200
    try:
        wait_for_chrome_debug_port(timeout=8)
    except Exception as exc:
        return jsonify({"ok": False, "needs_login": False, "error": "Chrome 调试端口未就绪: " + str(exc)[:200]}), 200

    target_url = GLM_RESOURCE_PACKAGE_URL
    page = None
    try:
        try:
            page = find_chrome_page_by_url_on_port(target_url, timeout=2, port=9222)
        except Exception:
            try:
                page = find_chrome_page_by_url_on_port("open.bigmodel.cn", timeout=2, port=9222)
            except Exception:
                page = None
        if page is None:
            page = create_chrome_page_on_port(target_url, 9222)
        else:
            navigate_chrome_page(page, target_url)
        try:
            wait_for_discovery_page_ready(page, expected_url="open.bigmodel.cn", timeout=10)
        except Exception:
            pass
        time.sleep(4.5)
        info = _extract_glm_usage_from_page(page)
        if not info.get("logged_in"):
            return jsonify({"ok": False, "needs_login": True, "url": info.get("url", target_url), "title": info.get("title", ""), "hint": "请先在 Chrome（端口 9222 的持久化 profile）中登录智谱开放平台"}), 200
        if not info.get("packages") and not info.get("cards"):
            time.sleep(3.0)
            info = _extract_glm_usage_from_page(page)
        app_log("info", "settings.model_usage_fetched", packages=len(info.get("packages") or []), cards=len(info.get("cards") or []))
        return jsonify({
            "ok": True,
            "needs_login": False,
            "url": info.get("url", target_url),
            "title": info.get("title", ""),
            "packages": info.get("packages") or [],
            "cards": info.get("cards") or [],
            "raw_text": (info.get("raw_text") or "")[:2000],
        })
    except Exception as exc:
        app_log("warn", "settings.model_usage_failed", error=str(exc)[:200])
        return jsonify({"ok": False, "needs_login": False, "error": "抓取资源包余量失败: " + str(exc)[:200]}), 200


def extract_template_text_from_html(raw_html):
    text = str(raw_html or "")
    text = re.sub(r"(?is)<script[^>]*>.*?</script>", " ", text)
    text = re.sub(r"(?is)<style[^>]*>.*?</style>", " ", text)
    text = re.sub(r"(?is)<noscript[^>]*>.*?</noscript>", " ", text)
    text = re.sub(r"(?i)</?(?:p|div|section|article|h[1-6]|li|br|blockquote|tr|td|th)[^>]*>", "\n", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    lines = []
    for line in text.splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if len(line) >= 2:
            lines.append(line)
    return "\n".join(lines)


def fetch_template_reference(template_url):
    template_url = str(template_url or "").strip()
    if not template_url:
        return {"url": "", "text": "", "error": ""}
    parsed = urllib.parse.urlparse(template_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise RuntimeError("模板链接必须是 http/https 地址")
    try:
        resp = requests.get(template_url, timeout=12, headers={
            "User-Agent": "Mozilla/5.0 MediaPublisherStyleTester/1.0",
            "Accept": "text/html,application/xhtml+xml,application/xml,text/plain;q=0.9,*/*;q=0.8",
        })
    except Exception as exc:
        raise RuntimeError("读取模板链接失败: " + str(exc))
    if resp.status_code >= 400:
        raise RuntimeError("读取模板链接失败: HTTP " + str(resp.status_code))
    content_type = (resp.headers.get("Content-Type") or "").lower()
    raw = resp.text or ""
    if "html" in content_type or "<html" in raw.lower() or "<body" in raw.lower():
        text = extract_template_text_from_html(raw)
    else:
        text = html_lib.unescape(raw)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > 5000:
        text = text[:5000]
    return {"url": template_url, "text": text, "error": ""}


def normalize_style_similarity_text(text):
    text = str(text or "").lower()
    return "".join(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]+", text))


def count_style_output_words(text):
    text = str(text or "").strip()
    if not text:
        return 0
    cjk = len(re.findall(r"[\u3400-\u9fff]", text))
    latin = len(re.findall(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*", re.sub(r"[\u3400-\u9fff]", " ", text)))
    return cjk + latin


# 字数容差：差一点点（默认 8%，最少 20 字）就不再进修正循环。
# 2026-11-05 实测的教训：380~480 的区间，模型首轮写了 349（只差 31 字），
# 然后「扩写→续写→压缩→压缩→续写」五轮互相打架（349→334→532→505→331→456），
# 一篇 456 字的短文烧掉 238 秒，比 1100 字的长文还慢。短文尤其吃亏：
# 220~340 的微头条，一个「差 20 字」就要重写整篇。8% 的容差对读者无感，对延迟是救命。
def _style_word_tolerance(min_words, max_words):
    return max(20, int(round(max(min_words, 1) * 0.08)))


def style_word_count_within_tolerance(count, min_words, max_words):
    tol = _style_word_tolerance(min_words, max_words)
    return (min_words - tol) <= count <= (max_words + tol)


def split_style_reference_paragraphs(text):
    raw = re.split(r"\n\s*\n|\r\n\s*\r\n", str(text or "").strip())
    paragraphs = []
    for part in raw:
        part = re.sub(r"\s+", " ", part).strip()
        if part:
            paragraphs.append(part)
    if len(paragraphs) <= 1:
        paragraphs = [p.strip() for p in re.split(r"(?<=[。！？!?])\s*", str(text or "")) if p.strip()]
    return paragraphs[:12]


def _style_ngram_set(text, n=8):
    cleaned = normalize_style_similarity_text(text)
    if len(cleaned) < n:
        return set([cleaned]) if cleaned else set()
    return set(cleaned[i:i + n] for i in range(0, len(cleaned) - n + 1))


def _longest_common_substring_length(a, b):
    a = normalize_style_similarity_text(a)[:2600]
    b = normalize_style_similarity_text(b)[:2600]
    if not a or not b:
        return 0
    previous = [0] * (len(b) + 1)
    best = 0
    for i in range(1, len(a) + 1):
        current = [0] * (len(b) + 1)
        ca = a[i - 1]
        for j in range(1, len(b) + 1):
            if ca == b[j - 1]:
                value = previous[j - 1] + 1
                current[j] = value
                if value > best:
                    best = value
        previous = current
    return best


def _find_reused_reference_phrases(reference_text, generated_text, limit=8):
    generated_clean = normalize_style_similarity_text(generated_text)
    found = []
    seen = set()
    sentences = re.split(r"[。！？!?；;\n]+", str(reference_text or ""))
    for sentence in sentences:
        sentence = re.sub(r"\s+", "", sentence).strip()
        cleaned = normalize_style_similarity_text(sentence)
        if len(cleaned) >= 12 and cleaned in generated_clean and cleaned not in seen:
            found.append(sentence[:36])
            seen.add(cleaned)
        if len(found) >= limit:
            break
    if len(found) < limit:
        ref_clean = normalize_style_similarity_text(reference_text)
        out_ngrams = _style_ngram_set(generated_text, n=14)
        for gram in out_ngrams:
            if len(gram) >= 14 and gram in ref_clean and gram not in seen:
                found.append(gram[:24])
                seen.add(gram)
            if len(found) >= limit:
                break
    return found


def analyze_style_similarity(reference_text, generated_text, platform=""):
    ref_clean = normalize_style_similarity_text(reference_text)
    gen_clean = normalize_style_similarity_text(generated_text)
    if not ref_clean or not gen_clean:
        return {
            "score": 0,
            "overlap_ratio": 0,
            "max_common_chars": 0,
            "duplicated_phrases": [],
            "risk": "low",
            "warning": "",
            "rewritten": False,
        }
    ref_grams = _style_ngram_set(reference_text, n=8)
    gen_grams = _style_ngram_set(generated_text, n=8)
    common_grams = ref_grams & gen_grams
    overlap_ratio = len(common_grams) / max(1, min(len(ref_grams), len(gen_grams)))
    max_common = _longest_common_substring_length(reference_text, generated_text)
    duplicated = _find_reused_reference_phrases(reference_text, generated_text)
    strict = platform == "toutiao_micro"
    score = min(1.0, overlap_ratio * 1.35 + max(0, max_common - 10) / 80 + len(duplicated) * 0.08)
    high = bool(duplicated) or max_common >= (16 if strict else 20) or overlap_ratio >= (0.18 if strict else 0.24)
    medium = max_common >= (12 if strict else 16) or overlap_ratio >= (0.12 if strict else 0.18)
    risk = "high" if high else ("medium" if medium else "low")
    warning = ""
    if high:
        warning = "生成内容和参考正文存在明显复用表达，已要求模型换说法。"
    elif medium:
        warning = "生成内容和参考正文有局部相似，建议人工确认。"
    return {
        "score": round(score, 4),
        "overlap_ratio": round(overlap_ratio, 4),
        "max_common_chars": int(max_common),
        "duplicated_phrases": duplicated,
        "risk": risk,
        "warning": warning,
        "rewritten": False,
    }


def build_style_rewrite_prompts(platform, target_name, topic, style_prompt, reference_text, previous_result, similarity):
    duplicated = similarity.get("duplicated_phrases") or []
    avoid_lines = "\n".join("- " + str(x) for x in duplicated[:8]) or "- 避免复用参考正文里的连续长短语"
    system_prompt = (
        "你是中文内容改写质检编辑。任务是保留目标平台风格和内容方向，"
        "但必须把与参考正文相同或高度相似的表达全部换掉。禁止生成中国领导人相关内容。"
    )
    user_prompt = (
        "测试主题：" + topic + "\n"
        "目标平台：" + target_name + "\n\n"
        "平台边界配置：\n" + style_prompt + "\n\n"
        "参考正文（只学习节奏、句式密度、口语程度，不可复用具体表达）：\n"
        + str(reference_text or "")[:2600] + "\n\n"
        "上一版生成：\n"
        "标题：" + str(previous_result.get("title") or "") + "\n"
        "正文：\n" + str(previous_result.get("content") or "") + "\n\n"
        "必须避开的重复表达：\n" + avoid_lines + "\n\n"
        "改写要求：\n"
        "1) 不改变测试主题和目标平台；\n"
        "2) 不连续复用参考正文超过 8 个汉字，不照搬句子、比喻、转折和收尾；\n"
        "3) 可以学习参考正文的段落长短、推进顺序和语气强度；\n"
        "4) 输出要像重新写的一版，而不是同义词替换；\n"
        "5) 严格输出 JSON，且仅输出 JSON，结构为 {\"title\":\"...\",\"content\":\"...\",\"analysis\":\"...\"}。"
    )
    return system_prompt, user_prompt


def build_style_word_fix_prompts(platform, target_name, topic, style_prompt, reference_text, previous_result, fix_type, min_words, max_words):
    """3 次重试后字数仍不达标时的定向修正：扩写或压缩到目标区间。"""
    prev_content = str(previous_result.get("content") or "")
    prev_title = str(previous_result.get("title") or topic)
    prev_count = count_style_output_words(prev_content)
    target = (min_words + max_words) // 2
    reference_block = ""
    if reference_text:
        reference_block = "参考正文（只学习节奏，不照抄）：\n" + str(reference_text)[:2000] + "\n\n"
    if fix_type == "expand":
        gap = max(20, target - prev_count)
        system_prompt = (
            "你是中文内容扩写编辑。任务是在保持原意、风格和结构的基础上，"
            "把正文扩写到目标字数区间，禁止灌水、堆砌空话或重复句。禁止生成中国领导人相关内容。"
        )
        guidance = (
            "扩写要求：\n"
            "0) 【只许增不许减】上一版正文里的每一句有效内容都要原样保留，"
            "不许删句、不许合并段落、不许改写压缩。只能在段落之间或段尾插入新内容。"
            "改完的总字数必须比上一版多，比上一版短就算失败；\n"
            "1) 保持原标题、主题和核心观点不变；\n"
            "2) 补充的是具体内容，不是形容词：多给一条能被验证的规则/流程/口径，"
            "或者多给一层判断和它成立的条件；不许用『随着…发展』这类话凑字数；\n"
            "3) 段落衔接要自然，不能看出明显拼凑痕迹；\n"
            "4) 目标总字数约 %s 字（上一版 %s 字），至少增加 %s 字有效内容。"
        ) % (target, prev_count, gap)
        action = "扩写"
    elif fix_type == "append":
        # 整篇重写常常又把长度压回去，所以后几轮只要增量段落，由调用方本地追加。
        # 既要补够下限，也不能一口气冲过上限（实测出现过 802 → 1180 直接超上限）。
        room = max(40, max_words - prev_count)
        gap = max(40, min(max(60, target - prev_count), room - 40 if room > 120 else room))
        gap_max = max(gap + 40, room)
        paras = max(1, int(round(gap / 180.0)))
        system_prompt = (
            "你是中文内容续写编辑。任务是在已有正文之后追加新段落，只输出新增段落本身，"
            "不要重复、不要改写已有内容。禁止灌水、堆砌空话或重复句。禁止生成中国领导人相关内容。"
        )
        guidance = (
            "续写要求：\n"
            "1) 只输出新增段落，绝对不要重复已有正文里的任何句子；\n"
            "2) 新增内容必须落在 %s~%s 字之间（少了补不够，多了会让全文超上限），建议写 %s 段；\n"
            "3) 内容方向：延伸分析、补充具体案例、给出影响判断或收束观点；\n"
            "4) 与已有正文自然衔接，不要用总结腔套话；\n"
            "5) 【不许重复素材】已有正文里出现过的人物、场景、比喻、例子一律不能再用"
            "（比如原文已经写过『妹妹那锅汤』，就不能再拿这锅汤说事）。新增段落必须带来"
            "正文里还没有的具体内容：另一个场景、另一组人、一个反面情况，或者一条之前没提的细节；\n"
            "6) 【不许二次收尾】已有正文多半已经写过结尾句（『说到底』『总之』『以后』这类）。"
            "新增段落不要再来一次总结、升华或展望，直接写具体内容，写完就停；\n"
            "7) 不要新增小标题，不要编号，段落长短照旧错开。"
        ) % (gap, gap_max, paras)
        action = "续写"
    else:
        gap = max(20, prev_count - target)
        system_prompt = (
            "你是中文内容压缩编辑。任务是在保留核心观点和关键信息的前提下，"
            "把正文压缩到目标字数区间，禁止删掉关键论点或必要背景。禁止生成中国领导人相关内容。"
        )
        guidance = (
            "压缩要求：\n"
            "1) 保留原标题、主题和核心论点；\n"
            "2) 删除重复观点、冗余修饰和无效过渡；\n"
            "3) 合并意思相近的段落，长句改短句；\n"
            "4) 【别删过头】目标总字数约 %s 字（上一版 %s 字），删到 %s~%s 字就停手，"
            "绝不能低于 %s 字。压到区间以下和压不下来一样算失败；\n"
            "5) 删的必须是重复观点和空话，事实、数据口径、判断句一律留着。"
        ) % (target, prev_count, min_words, max_words, min_words)
        action = "压缩"
    # 注意：% 格式化只能作用在纯字面量模板上。topic / target_name / reference_block /
    # style_prompt 都是动态文本，且 style_prompt 必然含字面 %（滑杆生成的
    # 「贴近度 75%、去重强度 100%」），拼进格式串会被当成格式符而抛 ValueError。
    if fix_type == "append":
        tail = (
            "已有正文（%s 字，目标区间 %s~%s 字，还差 %s 字）：\n"
            "标题：%s\n"
            "正文：\n%s\n\n"
            "%s\n"
            "严格输出 JSON，且仅输出 JSON，结构为 {\"content\":\"新增段落，多段用 \\n\\n 分隔\"}。"
            "content 里只放新增段落，不要包含已有正文。"
        ) % (prev_count, min_words, max_words, max(0, min_words - prev_count),
             prev_title, prev_content, guidance)
    else:
        tail = (
            "上一版正文（%s 字，需要%s到 %s~%s 字区间）：\n"
            "标题：%s\n"
            "正文：\n%s\n\n"
            "%s\n"
            "严格输出 JSON，且仅输出 JSON，结构为 {\"title\":\"...\",\"content\":\"...\",\"analysis\":\"...\"}。"
            "analysis 用 80~180 字说明本次%s的思路。"
        ) % (prev_count, action, min_words, max_words, prev_title, prev_content, guidance, action)
    user_prompt = (
        "测试主题：" + topic + "\n"
        "目标平台：" + target_name + "\n\n"
        + reference_block
        + "平台边界配置：\n" + style_prompt + "\n\n"
        + tail
    )
    return system_prompt, user_prompt


def build_style_test_prompts(platform, target_name, topic, style_prompt, reference_text, stance=None):
    reference_text = str(reference_text or "").strip()
    stance_persona = _build_stance_persona(str(stance or "neutral").strip().lower())
    anti_cliche = globals().get("_ANTI_CLICHE_BLOCK", "")
    # 微头条换短评专用规则（闲聊体）。这里拼的是第二份，第一份已经在 build_style_prompt
    # 里按字数选过一遍了；两处必须用同一套，否则后半段的硬规则会把闲聊体又拉回评论员腔。
    if platform == "toutiao_micro":
        anti_cliche = globals().get("_ANTI_CLICHE_BLOCK_MICRO") or anti_cliche
    if platform == "toutiao_micro" and reference_text:
        system_prompt = (
            "你是微头条仿写编辑。你的第一优先级是学习用户给出的原链接正文的真实表达方式，"
            "包括句式长短、口语程度、信息推进顺序、情绪强度和收尾方式。"
            "禁止生成中国领导人相关内容。\n" + stance_persona
        )
        user_prompt = (
            "【唯一主题，全文必须围绕它，第一段就要点明它】" + topic + "\n"
            "目标平台：" + target_name + "\n\n"
            "原链接正文（这是最高优先级，只学习风格和节奏，不照抄事实和句子）：\n"
            + reference_text + "\n\n"
            "边界配置（只作为字数、安全和平台边界，不能覆盖原文风格）：\n"
            + style_prompt + "\n\n"
            "生成要求：\n"
            "1) 必须像真人刷到这类内容后写的一条微头条，不要写公众号文章、新闻通稿、科普模板或AI总结；\n"
            "2) 严格贴近原文的表达节奏：如果原文是短句闲聊，就用短句闲聊；如果原文是故事推进，就用故事推进；\n"
            "3) 不要使用“背景是”“建议检查”“保护信息安全，从细节做起”“多数人没注意”这类模板句，除非原文里本来就是这种语气；\n"
            "4) 内容必须紧扣上面的唯一主题重写，保留自然观点和细节感，不编造具体数据，不得跑题写无关内容或无关人物；\n"
            "5) 禁止连续复用原文超过 8 个汉字，禁止照搬原文句子、比喻、转折和收尾；\n"
            "6) 不出现 AI、ChatGPT、GLM、模型 等字眼；\n"
            "7) 严格输出 JSON，且仅输出 JSON，结构为 {\"title\":\"...\",\"content\":\"...\",\"analysis\":\"...\"}。"
            "analysis 用 80~180 字说明模仿了原文哪些风格特征。\n\n" + anti_cliche +
            "\n\n【再次强调】本篇唯一要写的主题就是『" + topic + "』，任何段落、人物、例子都只能围绕它，"
            "绝不许写共享单车、木工、邻居等无关内容，不确定时就直接围绕该主题展开。"
        )
        return system_prompt, user_prompt, 0.42
    is_micro = platform == "toutiao_micro"
    if is_micro:
        # 微头条是闲聊体，不能套「长期在写的人」那套人设 —— 那套一开口就是评论员腔。
        system_prompt = (
            "你是微头条上一个爱说话的普通网友，不是编辑，也不是评论员。"
            "你发的东西就是刷手机时随手写的一条：只聊一件小事，说说自己的直觉反应，"
            "不总结、不升华、不给人建议，也绝不编自己没见过的现场（『我昨天在店里看到』这种一律不要）。"
            "禁止生成中国领导人相关内容。\n" + stance_persona
        )
    else:
        system_prompt = (
            "你是这个领域里一个长期在写的人，不是内容编辑，也不是助手。"
            "你写稿靠的是你知道的东西和能查证的事实，不靠编故事。"
            "宁可用『很多人』『不少地方』这种泛称，也绝不捏造一个具体的人名、一场对话、一个数字出来。"
            "禁止生成中国领导人相关内容。\n" + stance_persona
        )
    user_prompt = (
        "【唯一主题，全文必须围绕它，第一段就要点明它】" + topic + "\n"
        "目标平台：" + target_name + "\n\n"
        "平台风格配置：\n" + style_prompt + "\n\n"
        "模板参考（可为空，只学习文风、结构和表达节奏，不要照抄）：\n" + (reference_text or "无") + "\n\n"
        "禁止连续复用模板参考超过 8 个汉字，不照搬参考中的完整句子、比喻和收尾。\n"
        "必须紧扣上面的唯一主题展开，所有段落和例子都服务于该主题，不得跑题写无关内容或无关人物。\n"
        + (
            "写完自己回头查一遍：有没有一句在总结、在升华、在给人建议？有就删掉。"
            "有没有一整段全是信息、没有半点个人反应？加一句『我觉得』『反正我看着』这种。"
            "标题里有没有『这手笔够狠』『意味着什么』这类评论词？改成『谁+什么』。"
            if is_micro else
            "写完自己回头查一遍：有没有一个『我妹』『楼下老周』这种编出来的角色？有就删掉，"
            "换成实打实的信息和对读者说的话；有没有一句敢下的判断？没有就补上。"
        ) + "\n"
        "请严格输出 JSON，且仅输出 JSON，结构为："
        "{\"title\":\"...\",\"content\":\"...\",\"analysis\":\"...\"}。"
        "analysis 用 80~180 字说明这版内容如何贴合平台风格、字数和模板，必须用简体中文。\n\n" + anti_cliche +
        "\n\n【再次强调】本篇唯一要写的主题就是『" + topic + "』，任何段落、人物、例子都只能围绕它，"
        "绝不许写共享单车、木工、邻居等无关内容，不确定时就直接围绕该主题展开。"
    )
    # temperature 从 0.4 提到 0.62：低温度下模型总往最稳妥、最像通稿的表达上收敛，
    # 真人感需要一点随机性（用词、切入角度、句子长短）。上限卡在 0.7，再高开始跑题。
    return system_prompt, user_prompt, 0.62


def extract_style_reference_body_text(reference_text):
    text = str(reference_text or "").replace("\u00a0", " ").strip()
    if not text:
        return ""
    marker = re.search(r"(?:^|\n)\s*(?:原文正文|原帖正文|正文全文|原文全文|正文片段)\s*[:：]\s*", text)
    if marker:
        start = marker.end()
        tail = text[start:]
        stop = re.search(
            r"\n\s*(?:风格提取|标题方式|语气|结构|开头方式|来源平台|社区|作者|作者主页|作者粉丝|"
            r"作者领域|作者标识|点赞|评论|阅读|帖子标签)\s*[:：]",
            tail,
        )
        text = tail[:stop.start()] if stop else tail
    cleaner = globals().get("_clean_discovery_source_text")
    if callable(cleaner):
        return cleaner(text, 3000)
    text = re.sub(r"\r\n?", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text[:3000].strip()


@app.route("/api/style/analyze-reference", methods=["POST"])
def analyze_style_reference_api():
    """分析模板/原帖正文的段落主旨和可迁移风格，供风格中心调试使用。"""
    data = request.get_json() or {}
    platform = data.get("platform") or "toutiao_micro"
    if platform not in DEFAULT_STYLE_PROFILES:
        return jsonify({"detail": "暂只支持百家号、微信公众号、头条文章和微头条的风格分析"}), 400
    template_url = str(data.get("template_url") or "").strip()
    template_text = str(data.get("template_text") or "").strip()
    try:
        fetched = {"url": template_url, "text": "", "error": ""}
        if template_url and not template_text:
            fetched = fetch_template_reference(template_url)
        raw_reference_text = template_text or fetched.get("text") or ""
        reference_text = extract_style_reference_body_text(raw_reference_text) or str(raw_reference_text or "").strip()[:3000]
        if not reference_text:
            return jsonify({"detail": "请先提供模板链接或模板文本"}), 400
        assert_not_political_content({"title": "风格分析", "content": reference_text}, "风格分析模板")
        target_name = hotspot_publish_platform_name(platform)
        paragraphs = split_style_reference_paragraphs(reference_text)
        paragraph_text = "\n".join("%s. %s" % (idx + 1, p[:500]) for idx, p in enumerate(paragraphs[:10]))
        system_prompt = (
            "你是中文内容风格分析师。你只抽象风格、结构和表达策略，不复述原文句子。"
            "禁止生成中国领导人相关内容。"
        )
        user_prompt = (
            "目标平台：" + target_name + "\n\n"
            "待分析正文分段：\n" + paragraph_text + "\n\n"
            "请输出 JSON，且仅输出 JSON，结构为：\n"
            "{"
            "\"paragraphs\":[{\"idx\":1,\"main_idea\":\"主旨\",\"style\":\"这一段的写法\",\"usable_style\":\"可迁移到新内容的写法\",\"avoid_copy\":\"不能照搬的表达类型\"}],"
            "\"style_profile\":{\"title_rule\":\"标题策略\",\"tone\":\"语气\",\"structure\":\"结构\",\"opening\":\"开头方式\",\"paragraph_rule\":\"段落节奏\",\"ending\":\"结尾方式\",\"material_usage\":\"参考素材使用方式\",\"forbidden\":\"禁用表达\",\"extra_prompt\":\"给生成模型的额外提示\"},"
            "\"copy_rules\":[\"规则1\",\"规则2\"],"
            "\"summary\":\"80字以内总结\"\n"
            "}\n"
            "要求：\n"
            "1) 每段只写主旨和写法，不摘抄原句；\n"
            "2) style_profile 要能直接用于生成一篇新主题内容；\n"
            "3) 明确提醒不能复用原文完整表达、句子、比喻和收尾。"
        )
        raw = call_glm_chat([
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ], temperature=0.35, max_tokens=2200, response_format={"type": "json_object"})
        obj = parse_glm_article_json(raw, context="风格原文分析")
        if not isinstance(obj.get("paragraphs"), list):
            obj["paragraphs"] = []
        if not isinstance(obj.get("style_profile"), dict):
            obj["style_profile"] = {}
        if not isinstance(obj.get("copy_rules"), list):
            obj["copy_rules"] = []
        return jsonify({
            "ok": True,
            "platform": platform,
            "platform_label": target_name,
            "template": {
                "url": template_url,
                "used_chars": len(reference_text),
                "reference_text": reference_text,
                "source_text": (fetched.get("text") or "")[:3000],
                "manual_text": template_text[:3000],
            },
            "analysis": {
                "paragraphs": obj.get("paragraphs", [])[:10],
                "style_profile": obj.get("style_profile") or {},
                "copy_rules": obj.get("copy_rules", [])[:10],
                "summary": str(obj.get("summary") or "").strip(),
            },
        })
    except RuntimeError as exc:
        status = 400 if "禁止生成或发布" in str(exc) or "模板链接" in str(exc) else 500
        app_log("error" if status >= 500 else "warn", "style.analyze_failed", platform=platform, error=str(exc))
        return jsonify({"detail": str(exc), "blocked": "禁止生成或发布" in str(exc)}), status


# ── 正文自动配图：让模型按段落给出可搜的图片关键词，再走素材中心的搜图入库链路 ──
STYLE_IMAGE_MAX = 4

# 配图黑名单：搜图结果的标题/来源页/搜图词里出现这些词就跳过这张，取下一张候选。
# 图片换一张的成本很低，所以宁可过滤狠一点，也不要让时政、宣传物料类画面混进正文。
STYLE_IMAGE_BLOCK_WORDS = (
    # 时政、党政军
    "二十大", "十九大", "十八大", "党代会", "党建", "党委", "党支部", "党课", "入党", "党史",
    "党旗", "国旗", "国徽", "天安门", "人民大会堂", "总书记", "国家主席", "领导人", "书记",
    "国务院", "中央政府", "人民政府", "政协", "人大代表", "两会", "政治", "时政", "反腐",
    "纪委", "统战", "宣传部", "意识形态", "军委", "解放军", "武警", "阅兵", "军演", "战争",
    "选举", "总统", "首相", "议会", "白宫", "抗议", "游行", "示威",
    # 宣传物料（不是实拍照片，插进正文很违和）
    "海报", "展板", "宣传画", "宣传栏", "作品展", "主题展", "手抄报", "黑板报", "背景墙",
    "喜迎", "献礼", "标语", "口号", "模板下载", "素材下载",
)


def _style_image_candidate_ok(candidate, keyword=""):
    """搜图候选是否可用：标题、来源页、URL、搜图词命中黑名单或时政词就淘汰。"""
    text = " ".join([
        str(candidate.get("title") or ""),
        str(candidate.get("page_url") or ""),
        str(candidate.get("url") or ""),
        str(keyword or ""),
    ])
    for word in STYLE_IMAGE_BLOCK_WORDS:
        if word in text:
            return False, word
    hits = detect_political_terms(candidate.get("title") or "")
    if hits:
        return False, hits[0]
    return True, ""


def split_style_content_paragraphs(content):
    if isinstance(content, list):
        content = "\n\n".join(str(p).strip() for p in content if str(p).strip())
    return [p.strip() for p in re.split(r"\n{2,}", str(content or "")) if p.strip()]


# 视觉审核用的渠道：默认走设置里的 bigmodel / glm-4.5v。
# 实测 agnes-2.5-flash 遇到涉政画面直接返回空内容，没法用来判断；glm-4.5v 能准确指出涉政 + 海报。
STYLE_IMAGE_REVIEW_PROVIDER = os.environ.get("STYLE_IMAGE_REVIEW_PROVIDER", "bigmodel")
STYLE_IMAGE_REVIEW_MODEL = os.environ.get("STYLE_IMAGE_REVIEW_MODEL", "glm-4.5v")
# 每处配图最多送审几张候选；额度用完就不配这张图（绝不插入没过审的图）
STYLE_IMAGE_REVIEW_TRIES = 5
_STYLE_VISION_CONF = {}


def _read_material_asset_bytes(asset):
    """把已入库素材的本地文件读回字节，供视觉审核复用；读不到返回 (None, "")。"""
    rel = str((asset or {}).get("local_path") or "")
    if not rel:
        return None, ""
    try:
        path = rel if os.path.isabs(rel) else os.path.join(DATA_DIR, rel)
        with open(path, "rb") as fh:
            return fh.read(), str(asset.get("mime_type") or "image/jpeg")
    except Exception as exc:
        app_log("warn", "style.image_local_read_failed", path=rel, error=str(exc))
        return None, ""


def _resolve_style_vision_conf():
    """从工作台的 data/setting/llm.json 里取视觉渠道的 base_url / api_key。

    工作台的 GET /api/setting/llm 只返回打码后的 key，所以这里直接读盘。
    解析结果缓存在进程内；渠道缺失时返回 None，调用方回退到 call_glm_chat。
    """
    if _STYLE_VISION_CONF:
        return _STYLE_VISION_CONF.get("conf")
    conf = None
    try:
        path = os.path.join(BASE_DIR, "..", "..", "..", "data", "setting", "llm.json")
        with open(os.path.abspath(path), "r", encoding="utf-8") as fp:
            cfg = json.load(fp) or {}
        entry = ((cfg.get("providers") or {}).get(STYLE_IMAGE_REVIEW_PROVIDER) or {})
        base_url = str(entry.get("base_url") or "").rstrip("/")
        api_key = str(entry.get("api_key") or "")
        if base_url and api_key:
            conf = {
                "base_url": base_url,
                "api_key": api_key,
                "model": STYLE_IMAGE_REVIEW_MODEL or str(entry.get("model") or ""),
            }
        else:
            app_log("warn", "style.vision_provider_missing", provider=STYLE_IMAGE_REVIEW_PROVIDER)
    except Exception as exc:
        app_log("warn", "style.vision_conf_failed", error=str(exc))
    _STYLE_VISION_CONF["conf"] = conf
    return conf


def _call_style_vision_model(messages):
    """把多模态消息发给视觉渠道，返回文本内容（可能是空串）。

    glm-4.5v 是思考型模型：默认会先写一大段 reasoning，token 预算被吃光后
    content 会被截断甚至为空（finish_reason=length）。所以这里关掉思考、把
    max_tokens 放宽，并在 content 为空时退回读 reasoning_content。
    """
    conf = _resolve_style_vision_conf()
    if not conf:
        return call_glm_chat(messages, temperature=0.0, max_tokens=400)
    payload = {"model": conf["model"], "messages": messages, "temperature": 0.0, "max_tokens": 1200}
    if "bigmodel" in conf["base_url"]:
        payload["thinking"] = {"type": "disabled"}
    resp = requests.post(
        conf["base_url"] + "/chat/completions",
        headers={"Authorization": "Bearer " + conf["api_key"], "Content-Type": "application/json"},
        json=payload,
        timeout=90,
    )
    if resp.status_code >= 400:
        raise RuntimeError("视觉模型 HTTP %s：%s" % (resp.status_code, resp.text[:200]))
    obj = resp.json() or {}
    choices = obj.get("choices") or []
    if not choices:
        return ""
    msg = choices[0].get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):
        content = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    text = str(content or "").strip()
    if not text:
        text = str(msg.get("reasoning_content") or "").strip()
    return text


def review_style_image_with_vision(image_bytes, mime_type, keyword, paragraph_text="", topic="", title=""):
    """用视觉模型看一眼这张图：是否涉政、是否是宣传物料、是否和段落内容相符。

    返回 (ok, reason)。请求本身失败（网络、限流、渠道没配）由调用方放行；
    但模型明确返回空内容 / 拒绝描述时判为不通过——实测涉政画面正是这个表现。
    """
    if not image_bytes:
        return True, ""
    if len(image_bytes) > 5 * 1024 * 1024:
        return True, "图片过大跳过视觉审核"
    import base64
    data_url = "data:%s;base64,%s" % (mime_type or "image/jpeg", base64.b64encode(image_bytes).decode("ascii"))
    ask = (
        "你是自媒体文章的配图审核员，标准要严，拿不准就判不通过。\n"
        "文章主题：" + str(topic or "")[:80] + "\n"
        "文章标题：" + str(title or "")[:80] + "\n"
        "这张图要插在下面这段正文后面：" + str(paragraph_text or "")[:220] + "\n"
        "搜图时用的关键词是「" + str(keyword or "") + "」。\n\n"
        "请只回答 JSON，判断三件事：\n"
        '1. political：画面里是否出现政治、政党、政府、军队、领导人、时政会议、政治口号或标语横幅；\n'
        '2. poster：是否是海报/展板/宣传图/表情包/带大量文字排版的物料，而不是自然的实拍照片。'
        '注意：图库水印（如摄图网、699pic、寻图网这类角标）只是版权水印，本身不算宣传物料，'
        '只要画面是正常实拍照片就判 false；\n'
        '3. relevant：画面主体是否真的能给上面这段正文当配图。'
        '只是「都跟关键词沾点边」不算相符，画面主体必须和这段正文讲的事对得上；'
        '如果只是同一大类的随便一张图（比如正文讲某个具体人物或事件，图里却是不相关的路人、其他场合），relevant 一律为 false。\n'
        '输出格式：{"political":true/false,"poster":true/false,"relevant":true/false,"desc":"一句话描述画面"}'
    )
    messages = [
        {"role": "user", "content": [
            {"type": "text", "text": ask},
            {"type": "image_url", "image_url": {"url": data_url}},
        ]},
    ]
    obj = None
    text = ""
    # 给两次机会：输出被截断、或者干脆没吐 JSON 都可能是偶发，重来一次再判。
    for _ in range(2):
        text = str(_call_style_vision_model(messages) or "").strip()
        if "{" in text and "}" in text:
            try:
                obj = json.loads(text[text.index("{"):text.rindex("}") + 1])
                break
            except Exception:
                obj = None
    if not isinstance(obj, dict):
        if not text:
            # 两次都返回空：视觉模型对敏感画面常常直接不出内容，按不通过处理。
            return False, "模型拒绝描述该图，疑似敏感画面"
        return False, "视觉审核未给出判断（%s）" % text[:60]
    desc = str(obj.get("desc") or "")[:80]
    if obj.get("political"):
        return False, "涉政画面（%s）" % desc
    if obj.get("poster"):
        return False, "宣传物料/海报（%s）" % desc
    if obj.get("relevant") is False:
        return False, "画面与主题不符（%s）" % desc
    return True, desc


def build_style_image_plan_prompts(topic, title, paragraphs, want):
    """让模型读完正文后，给出 want 张插图的位置 + 搜图关键词 + 图注。"""
    system_prompt = (
        "你是中文自媒体的图片编辑。你的任务是给一篇已经写好的文章挑选配图位置和搜图关键词。"
        "关键词必须来自你选中的那一段正文里真实出现的具体实物或场景，写成「主体 + 场景」两三个词，"
        "例如「厨房 切菜」「地铁站 早高峰」「笔记本电脑 桌面」「银杏 落叶 街道」。"
        "关键词还得是图库里真能搜到照片的词：选那种到处都拍得到的通用画面"
        "（如「汽车 起火」「消防员 救援」「高速公路 事故」），"
        "不要选只在这一件事里出现一次的具体细节（某处伤情、某个型号、某个人的细微动作），"
        "那种词图库里没有对应照片，只会把候选全数刷掉、白跑一趟。"
        "只挑那些确实有画面可拍的段落；如果全文都在讲某个具体人物、平台账号或抽象争议，"
        "找不到能拍成照片又对得上的场景，就宁可少给几张甚至给空数组，也不要硬凑一个泛泛的词。"
        "禁止写抽象概念（如「趋势」「影响」「思考」）；"
        "禁止写机构名、活动名、展览名、节日名、口号、人名；"
        "禁止任何政治、政党、政府、军队、领导人、时政会议相关内容；"
        "禁止「海报」「展板」「宣传」「素材」这类会搜到宣传物料而不是实拍照片的词。"
        "只输出 JSON，不要任何解释文字。"
    )
    body_lines = []
    for idx, para in enumerate(paragraphs, 1):
        body_lines.append("第 " + str(idx) + " 段：" + para[:160])
    user_prompt = (
        "文章主题：" + str(topic or "") + "\n"
        "文章标题：" + str(title or "") + "\n"
        "正文分段（共 " + str(len(paragraphs)) + " 段）：\n"
        + "\n".join(body_lines) + "\n\n"
        "请挑选 " + str(want) + " 个插图位置，要求：\n"
        "1. after_paragraph 是插图放在第几段之后（1~" + str(len(paragraphs)) + " 的整数），几张图不要放在同一段后面；\n"
        "2. keyword 是这张图的搜图关键词，必须贴合它所在段落写的内容；\n"
        "3. caption 是这张图的中文图注，10~20 字，不要复述原句。\n"
        "严格输出 JSON，结构为 "
        '{"images":[{"after_paragraph":1,"keyword":"关键词","caption":"图注"}]}'
    )
    return system_prompt, user_prompt


def plan_style_test_images(topic, result, want=2):
    """调模型拿配图计划；失败时退回「用主题当关键词、插在第 1 段后」。"""
    paragraphs = split_style_content_paragraphs(result.get("content"))
    if not paragraphs:
        return [], paragraphs
    want = max(1, min(STYLE_IMAGE_MAX, int(want or 2), len(paragraphs)))
    plan = []
    try:
        system_prompt, user_prompt = build_style_image_plan_prompts(topic, result.get("title"), paragraphs, want)
        raw = call_glm_chat([
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ], temperature=0.3, max_tokens=900, response_format={"type": "json_object"})
        text = str(raw or "").strip()
        if "{" in text and "}" in text:
            obj = json.loads(text[text.index("{"):text.rindex("}") + 1])
        else:
            obj = {}
        used_positions = set()
        for item in (obj.get("images") or [])[:STYLE_IMAGE_MAX]:
            if not isinstance(item, dict):
                continue
            keyword = _safe_material_text(item.get("keyword"), "", 40)
            if not keyword:
                continue
            # 关键词本身涉政/是宣传物料词，就整个跳过这一处配图，不给它搜的机会
            ok, hit = _style_image_candidate_ok({}, keyword)
            if not ok:
                app_log("warn", "style.image_keyword_blocked", keyword=keyword, hit=hit)
                continue
            pos = _to_int(item.get("after_paragraph"), 1, 1, len(paragraphs))
            while pos in used_positions and pos < len(paragraphs):
                pos += 1
            used_positions.add(pos)
            plan.append({
                "after_paragraph": pos,
                "keyword": keyword,
                "caption": _safe_material_text(item.get("caption"), keyword, 60),
            })
            if len(plan) >= want:
                break
    except Exception as exc:
        app_log("warn", "style.image_plan_failed", topic=topic[:60], error=str(exc))
    # 以前这里会退化成「拿主题当搜图词」，结果搜回来的图跟正文毫无关系。
    # 没有可用计划就不配图，交给调用方提示。
    return plan, paragraphs


def fetch_style_test_images(plan, engine="bing", paragraphs=None, review=True, topic="", title="", progress=True):
    """按配图计划搜图并入库，复用素材中心的下载/落库函数；失败的那张直接跳过。

    review=True 时每张候选（含复用的老素材）都要先过视觉模型（涉政 / 宣传物料 / 是否切题），
    不通过就换下一张；每处配图最多审 STYLE_IMAGE_REVIEW_TRIES 张，额度用完宁可不配图。

    progress=False 时不写 STYLE_TEST_PROGRESS：这条链路也被一键发布复用，
    发布过程中往「风格调试进度」里写阶段会让前端显示成正在跑风格调试。
    """
    engine = str(engine or "bing").strip().lower()
    if engine not in MATERIAL_IMAGE_SEARCH_ENGINES:
        engine = "bing"
    engine_chain = [engine] + [e for e in ("bing", "baidu", "google") if e != engine]
    paragraphs = paragraphs or []
    images = []
    for idx, item in enumerate(plan):
        keyword = item.get("keyword") or ""
        if progress:
            _style_test_stage("images", "正文配图（第 %s/%s 张：%s）" % (idx + 1, len(plan), keyword))
        pos = item.get("after_paragraph") or 1
        para_text = paragraphs[pos - 1] if 0 < pos <= len(paragraphs) else ""
        candidates = []
        engine_used = engine
        for try_engine in engine_chain:
            try:
                candidates = search_material_images_by_keyword(keyword, engine=try_engine, limit=10)
                engine_used = try_engine
                break
            except Exception as exc:
                app_log("warn", "style.image_search_failed", keyword=keyword, engine=try_engine, error=str(exc))
        if not candidates:
            continue
        asset = None
        review_desc = ""
        reviewed = 0
        for cand in candidates:
            source_url = cand.get("url") or ""
            if not source_url:
                continue
            ok, hit = _style_image_candidate_ok(cand, keyword)
            if not ok:
                app_log("info", "style.image_candidate_skipped", keyword=keyword, hit=hit, title=str(cand.get("title") or "")[:80])
                continue
            if review and reviewed >= STYLE_IMAGE_REVIEW_TRIES:
                # 审核额度用完就放弃这处配图：宁可少一张，也不能塞一张没过审的。
                app_log("info", "style.image_review_budget_exhausted", keyword=keyword, tried=reviewed)
                break
            existing = _existing_material_by_source_url(source_url)
            data, mime = None, ""
            if existing:
                if not review:
                    asset = existing
                    break
                # 复用素材也要过审：从本地文件读回字节，读不到就当没复用，重新下载。
                data, mime = _read_material_asset_bytes(existing)
                if not data:
                    existing = None
            if data is None:
                try:
                    data, mime = _download_material_image(source_url)
                except Exception as exc:
                    app_log("warn", "style.image_download_failed", keyword=keyword, error=str(exc))
                    continue
            if review:
                reviewed += 1
                if progress:
                    _style_test_stage("images", "正文配图（第 %s/%s 张：%s · 视觉审核）" % (idx + 1, len(plan), keyword))
                try:
                    passed, reason = review_style_image_with_vision(
                        data, mime, keyword, para_text, topic=topic, title=title)
                except Exception as exc:
                    # 网络/渠道故障不该把整个配图流程带崩，这种情况放行
                    passed, reason = True, ""
                    app_log("warn", "style.image_review_failed", keyword=keyword, error=str(exc))
                if not passed:
                    app_log("info", "style.image_review_rejected", keyword=keyword, reason=reason,
                            title=str(cand.get("title") or "")[:80])
                    continue
                review_desc = reason
            if existing:
                asset = existing
                break
            try:
                asset = _insert_material_asset(
                    title=cand.get("title") or (keyword + " 配图"),
                    source_type="style_image_" + engine_used,
                    source_url=source_url,
                    page_url=cand.get("page_url") or "",
                    data=data,
                    mime_type=mime,
                    tags="正文自动配图," + keyword,
                    description="风格测试自动配图，关键词：" + keyword,
                    raw=dict(cand, keyword=keyword, engine=engine_used, review=review_desc),
                )
                break
            except Exception as exc:
                app_log("warn", "style.image_save_failed", keyword=keyword, error=str(exc))
                asset = None
        if not asset:
            continue
        images.append({
            "after_paragraph": item.get("after_paragraph") or 1,
            "keyword": keyword,
            "caption": item.get("caption") or "",
            "asset_id": asset.get("id"),
            "url": asset.get("public_url") or "",
            "width": asset.get("width"),
            "height": asset.get("height"),
            "engine": engine_used,
            "page_url": asset.get("page_url") or "",
            "review": review_desc,
        })
    images.sort(key=lambda x: x.get("after_paragraph") or 0)
    return images


# ── 风格调试进度：把真实生成链路（安全检查→参考解析→生成→校验→改写）实时给前端展示 ──
STYLE_TEST_PROGRESS = {"running": False, "stage": "", "stage_label": "", "attempt": 0, "started_at": 0.0, "steps": [], "notes": []}
# 最近一次风格调试的完整结果。前端可能在生成途中切走（页面卸载 → 请求被取消），
# 但后端线程照常跑完，这里留一份快照，回到页面时用 /api/style/test/last 取回。
STYLE_TEST_LAST = {"payload": None, "error": "", "ts": 0.0}

# 生成历史（最近 N 次成功预览的裁剪版，存 app_settings）。供「生成历史」回放与
# 选题中心「今日方向 → 使用预生成内容」挑选。
STYLE_TEST_HISTORY_KEY = "style_test_history"
STYLE_TEST_HISTORY_MAX = 50


def _style_test_note(text):
    """生成过程中的流水注记（第 N 轮 X 字 / 字数不达标 / 改写 / 配图…），随 progress 给前端滚动展示。"""
    STYLE_TEST_PROGRESS["notes"].append({"ts": round(time.time(), 3), "text": str(text)})
    del STYLE_TEST_PROGRESS["notes"][:-60]


def _style_history_load():
    try:
        data = _dp_read_setting(STYLE_TEST_HISTORY_KEY, {})
        items = data.get("items") if isinstance(data, dict) else None
        if isinstance(items, list):
            return items
    except Exception:
        pass
    return []


def _style_history_save(items):
    try:
        _dp_write_setting(STYLE_TEST_HISTORY_KEY, {"items": items[:STYLE_TEST_HISTORY_MAX]})
    except Exception as exc:
        app_log("warn", "style.history_save_failed", error=str(exc))


def _style_history_entry(payload):
    """历史条目：丢 prompt/trace/template 这些大块，保留回放预览与预生成直用所需的字段。"""
    result = payload.get("result") or {}
    word_check = dict(payload.get("word_check") or {})
    word_check.pop("attempts", None)
    return {
        "ts": payload.get("_ts") or round(time.time(), 3),
        "platform": payload.get("platform"),
        "platform_label": payload.get("platform_label"),
        "meta": payload.get("meta"),
        "failed": bool(payload.get("failed")),
        "error": payload.get("error") or "",
        "stage_label": payload.get("stage_label") or "",
        "result": {
            "title": result.get("title"),
            "content": result.get("content"),
            "analysis": result.get("analysis"),
            "images": result.get("images"),
            "image_error": result.get("image_error"),
            "word_count": result.get("word_count"),
            "word_range": result.get("word_range"),
            "word_count_ok": result.get("word_count_ok"),
        },
        "word_check": word_check,
    }


def _style_history_add_failed(platform, platform_label, topic, category, sub,
                              run_provider, run_model, elapsed, error, stage_label,
                              min_words, max_words, attempt_count):
    """失败/中断也要落一条历史，否则「我刚点的那次怎么没了」根本查不到。

    失败的记录同样带分类与模型，方便回看「哪个模型/哪个方向老失败」；
    content 为空，前端不给回放、选题中心也不当预生成用。
    """
    try:
        meta = {
            "topic": topic,
            "category": category,
            "sub": sub,
            "category_label": (category + " · " + sub) if (category and sub) else (category or sub or topic),
            "provider": run_provider or str(globals().get("GLM_PROVIDER") or ""),
            "model": run_model or str(globals().get("GLM_DEFAULT_MODEL") or ""),
            "model_label": (
                (run_provider + " · " + run_model) if (run_provider and run_model)
                else ("默认链路 · " + str(globals().get("GLM_DEFAULT_MODEL") or "")) if globals().get("GLM_DEFAULT_MODEL")
                else "默认链路"
            ),
            "model_custom": bool(run_provider or run_model),
            "elapsed": round(elapsed, 1),
            "attempts": attempt_count,
            "images": 0,
            "word_min": min_words,
            "word_max": max_words,
            "word_ok": False,
        }
        entry = _style_history_entry({
            "_ts": time.time(),
            "platform": platform,
            "platform_label": platform_label,
            "meta": meta,
            "failed": True,
            "error": str(error or "")[:500],
            "stage_label": stage_label,
            "result": {},
            "word_check": {},
        })
        hist = _style_history_load()
        hist.insert(0, entry)
        _style_history_save(hist)
        app_log("info", "style.history_failed_recorded", platform=platform, stage=stage_label)
    except Exception as exc:  # 记历史失败绝不能盖掉原始错误
        app_log("warn", "style.history_failed_record_failed", error=str(exc)[:200])


def _style_test_stage(stage, label, **extra):
    now = time.time()
    steps = STYLE_TEST_PROGRESS["steps"]
    # dt = 进入本阶段时距上一阶段的花费（即上一阶段耗时）；首步 dt=0
    dt = round(max(0.0, now - steps[-1]["ts"]), 1) if steps else 0.0
    STYLE_TEST_PROGRESS.update({"running": True, "stage": stage, "stage_label": label})
    if extra:
        STYLE_TEST_PROGRESS.update(extra)
    steps.append({"stage": stage, "label": label, "ts": round(now, 3), "dt": dt})
    # 每个阶段都落一条运行日志，方便回看生成链路卡在哪一步
    app_log("info", "style.stage", stage=stage, label=label, dt=dt)


@app.route("/api/style/test/progress", methods=["GET"])
def style_test_progress_api():
    """返回风格调试生成的当前阶段快照，供前端渲染链路进度。"""
    snap = dict(STYLE_TEST_PROGRESS)
    snap["steps"] = list(STYLE_TEST_PROGRESS["steps"])
    snap["notes"] = list(STYLE_TEST_PROGRESS["notes"])
    snap["elapsed"] = round(time.time() - STYLE_TEST_PROGRESS["started_at"], 1) if STYLE_TEST_PROGRESS["running"] and STYLE_TEST_PROGRESS["started_at"] else 0
    return jsonify(snap)


@app.route("/api/style/test/last", methods=["GET"])
def style_test_last_api():
    """返回最近一次风格调试的完整结果，供前端中途切走后回来续上。"""
    return jsonify({
        "ok": True,
        "ts": round(STYLE_TEST_LAST.get("ts") or 0, 3),
        "error": STYLE_TEST_LAST.get("error") or "",
        "payload": STYLE_TEST_LAST.get("payload"),
    })


@app.route("/api/style/test", methods=["POST"])
def test_style_generation_api():
    """根据平台风格配置和模板链接生成预览，用于调试文本质量；不落库、不发布。"""
    data = request.get_json() or {}
    platform = data.get("platform") or "baijiahao"
    if platform not in DEFAULT_STYLE_PROFILES:
        return jsonify({"detail": "暂只支持百家号、微信公众号、头条文章和微头条的风格调试"}), 400
    # 「选模型」：本次生成可临时指定渠道池里的 渠道+模型（工作台 llm.json 的 provider 名），
    # 不传就走应用当前生效配置（call_glm_chat 的默认链路）。
    run_provider = str(data.get("provider") or "").strip()
    run_model = str(data.get("model") or "").strip()
    topic = str(data.get("topic") or "").strip()
    if not topic:
        return jsonify({"detail": "请输入测试主题"}), 400
    # 本次生成的展示元数据：分类（大类/细分）+ 渠道模型 + 总耗时，随结果一起回给前端
    category = str(data.get("category") or "").strip()
    sub = str(data.get("sub") or "").strip()
    run_started_at = time.time()
    app_log("info", "style.run_started", platform=platform, topic=topic[:40],
            category=(category + "/" + sub) if sub else category,
            provider=run_provider or "default",
            model=run_model or str(globals().get("GLM_DEFAULT_MODEL") or "default"),
            min_words=data.get("min_words") or "", max_words=data.get("max_words") or "")
    template_url = str(data.get("template_url") or "").strip()
    template_text = str(data.get("template_text") or "").strip()
    STYLE_TEST_PROGRESS.update({"running": False, "stage": "", "stage_label": "", "attempt": 0, "started_at": time.time(), "steps": [], "notes": []})
    _style_test_note("开始生成《%s》· %s · 字数 %s~%s" % (
        topic[:30],
        ((run_provider + " · " + run_model) if (run_provider and run_model)
         else ("默认链路 · " + str(globals().get("GLM_DEFAULT_MODEL") or "当前模型"))),
        _to_int(data.get("min_words") or 0, 0, 0, 500000) or "风格预设",
        _to_int(data.get("max_words") or 0, 0, 0, 500000) or "风格预设",
    ))
    STYLE_TEST_LAST.update({"payload": None, "error": "", "ts": 0.0})
    try:
        _style_test_stage("check", "安全检查（敏感内容过滤）")
        assert_not_political_content({"title": topic, "content": template_text}, "风格调试")
        fetched = {"url": template_url, "text": "", "error": ""}
        if template_url:
            _style_test_stage("fetch", "解析模板链接")
            fetched = fetch_template_reference(template_url)
            assert_not_political_content({"title": topic, "content": fetched.get("text") or ""}, "风格调试模板")
        raw_reference_text = template_text or fetched.get("text") or ""
        reference_text = extract_style_reference_body_text(raw_reference_text) or str(raw_reference_text or "").strip()[:3000]
        profile = get_style_profile(platform, style_key=data.get("style_key") or None)
        if isinstance(data.get("profile"), dict):
            profile = _sanitize_style_profiles({platform: data.get("profile")}, {platform: profile})[platform]
        target_name = hotspot_publish_platform_name(platform)
        # 「选字数」：前端可传 min_words/max_words 档位覆盖风格预设；不传维持原行为
        min_words = _to_int(data.get("min_words") or profile.get("min_words"), 700, 80, 5000)
        max_words = _to_int(data.get("max_words") or profile.get("max_words"), 900, 100, 5000)
        if max_words < min_words:
            min_words, max_words = max_words, min_words
        _style_test_stage("build", "组装风格配置与提示词")
        style_prompt = build_style_prompt(profile)
        system_prompt, user_prompt, temperature = build_style_test_prompts(
            platform,
            target_name,
            topic,
            style_prompt,
            reference_text,
            stance=profile.get("stance"),
        )
        target_words = (min_words + max_words) // 2
        word_rule = (
            "\n\n【硬性字数要求 - 必须严格遵守，否则视为失败】\n"
            "正文 content 字数必须落在 %s~%s 字区间，目标字数约 %s 字。\n"
            "字数统计规则：中文按单字计 1 字，英文/数字按单词计 1 字（如 'AI' 计 1 字，'2024' 计 1 字）。\n"
            "重要：标点符号、空格、换行都不计入字数。所以按你的习惯写「1000 字」通常只折算 850 字左右，\n"
            "务必按上面的规则自己多留 15%% 余量，宁可略微超出目标也不要不足。\n"
            "达标判定：content 字数 < %s 或 > %s 均视为失败。\n"
            "禁止用标题、话题标签、analysis 字段凑 content 字数；analysis 字段单独 80~180 字。\n"
            "请在动笔前先规划 3~5 段结构，每段落到 content 字段内，确保总字数达标。\n"
            "【输出格式硬性要求】\n"
            "只允许 title、content、analysis 三个字段，不得新增任何其他字段。\n"
            "content 必须是一个完整的 JSON 字符串，多个段落写在同一个字符串里、用 \\n\\n 分隔；\n"
            "严禁把每个段落写成独立的字段或独立的字符串，否则输出无法解析、视为失败。"
        ) % (min_words, max_words, target_words, min_words, max_words)
        # 输出 token 预算：按最坏情况（正文超出上限 + analysis + 标题 + JSON 转义）留足余量。
        # 2026-11-04：上限从 8000 提到 14000 —— 默认链路的 agnes-2.5-flash 是 thinking 模型，
        # 思考 token 也计入 max_tokens，900 字的稿子常因为预算被思考吃掉一半，正文只剩 480 字左右。
        out_tokens = max(2000, min(14000, int((max_words + 300) * 4 + 2000)))
        # 篇幅要求同时放在最前和最后：实测只挂末尾时，模型读完全部风格条款后已经"进入写作状态"，
        # 常把字数当成软建议（900 字的稿子稳定只写 600~750），后面靠 5 轮扩写硬补，一篇要十分钟。
        head_rule = (
            "【篇幅是第一优先】这一篇正文 content 必须落在 %s~%s 字（目标 %s 字）。"
            "先把篇幅写够，再谈语气和细节；写不够就是不合格，会被退回重写。\n\n"
        ) % (min_words, max_words, target_words)
        base_user_prompt = head_rule + user_prompt + word_rule
        result = None
        similarity = {}
        word_check = {}
        rewrite_applied = False
        attempts = []
        last_error = ""
        # 记录最后一次实际发送给模型的 prompt，供前端「风格中心」调试展示
        last_sent = {"system": system_prompt, "user": base_user_prompt}

        # 本次生成的模型入口：指定了 渠道/模型 就直连渠道池（llm_client.chat，实时读 llm.json），
        # 否则走 call_glm_chat 的默认链路（含备用渠道兜底）。三个调用点（生成/改写/字数修正）统一走这里。
        def _run_llm(messages, temperature, max_tokens):
            if run_provider or run_model:
                pool_chat = globals().get("chat")
                if not pool_chat:
                    raise RuntimeError("渠道池客户端未加载，无法使用指定模型")
                sem = globals().get("GLM_CONCURRENCY_SEMAPHORE")
                if sem is not None:
                    with sem:
                        return pool_chat(
                            messages, model=run_model or None, provider=run_provider or None,
                            temperature=temperature, max_tokens=max_tokens,
                            response_format={"type": "json_object"})
                return pool_chat(
                    messages, model=run_model or None, provider=run_provider or None,
                    temperature=temperature, max_tokens=max_tokens,
                    response_format={"type": "json_object"})
            return call_glm_chat(messages, temperature=temperature, max_tokens=max_tokens,
                                 response_format={"type": "json_object"})

        for attempt in range(1, 4):
            _style_test_stage("generate", "AI 正文生成（第 %s/3 轮）" % attempt, attempt=attempt)
            retry_note = ""
            if attempts:
                prev = attempts[-1]
                prev_count = prev.get("word_count", 0)
                if prev_count < min_words:
                    gap = min_words - prev_count
                    retry_note = (
                        "\n\n【字数不达标 - 必须扩写】\n"
                        "上一版正文 %s 字，距离最低 %s 字还差 %s 字。\n"
                        "扩写方向（任选 2~3 个，禁止灌水）：\n"
                        "- 补充具体场景、细节描写或对比案例；\n"
                        "- 增加转折、递进或因果分析的过渡段；\n"
                        "- 在关键观点后展开举例或反问收束；\n"
                        "- 丰富人物对话、动作或心理描写（适用时）。\n"
                        "禁止用空话、口号、重复句凑字数。"
                    ) % (prev_count, min_words, gap)
                elif prev_count > max_words:
                    gap = prev_count - max_words
                    retry_note = (
                        "\n\n【字数超标 - 必须压缩】\n"
                        "上一版正文 %s 字，超出最高 %s 字 %s 字。\n"
                        "压缩方向：\n"
                        "- 删除重复观点和冗余修饰；\n"
                        "- 合并意思相近的段落；\n"
                        "- 把长句改成短句，去掉无效连接词；\n"
                        "- 保留核心论点和关键案例，删掉次要展开。"
                    ) % (prev_count, max_words, gap)
            last_sent["user"] = base_user_prompt + retry_note
            try:
                raw = _run_llm([
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": base_user_prompt + retry_note},
                ], temperature, out_tokens)
                obj = parse_glm_article_json(raw, context="风格调试生成")
                title = str(obj.get("title") or topic).strip()
                content = obj.get("content") or ""
                if isinstance(content, list):
                    content = "\n\n".join(str(p).strip() for p in content if str(p).strip())
                content = str(content or "").strip()
                analysis = str(obj.get("analysis") or "").strip()
                if not title or not content:
                    raise RuntimeError("风格调试输出缺少 title/content")
            except RuntimeError as gen_exc:
                # 模型偶发返回空内容、或 JSON 解析失败：这一轮作废，直接进下一轮重来。
                # 之前这里没有捕获，第一次空返回就把整个请求打成 500，前端只剩空白预览。
                last_error = str(gen_exc)
                app_log("warn", "style.generate_attempt_failed", platform=platform, attempt=attempt, error=last_error)
                continue
            candidate = {
                "title": title[:60],
                "content": content,
                "analysis": analysis,
            }
            assert_not_political_content(candidate, "风格调试生成结果")
            word_count = count_style_output_words(content)
            candidate_similarity = analyze_style_similarity(reference_text, candidate.get("content") or "")
            attempts.append({
                "attempt": attempt,
                "word_count": word_count,
                "ok": min_words <= word_count <= max_words,
                "similarity_risk": candidate_similarity.get("risk"),
            })
            result = candidate
            similarity = candidate_similarity
            word_check = {
                "min": min_words,
                "max": max_words,
                "count": word_count,
                "ok": min_words <= word_count <= max_words,
                "attempts": attempts,
            }
            if word_check["ok"]:
                _style_test_note("第 %s 轮生成 %s 字，达标" % (attempt, word_count))
                break
            if style_word_count_within_tolerance(word_count, min_words, max_words):
                # 差个十几二十字，读者根本看不出来，没必要为它重写整篇。
                word_check["ok"] = True
                word_check["tolerated"] = True
                app_log("info", "style.word_count_tolerated", platform=platform,
                        count=word_count, min=min_words, max=max_words)
                _style_test_note("第 %s 轮 %s 字，在容差内（%s~%s ±%s），按达标处理" % (
                    attempt, word_count, min_words, max_words, _style_word_tolerance(min_words, max_words)))
                break
            last_error = "正文 %s 字，不在 %s-%s 字区间" % (word_count, min_words, max_words)
            _style_test_note("第 %s 轮 %s 字，不达标（目标 %s-%s）" % (attempt, word_count, min_words, max_words))
            app_log("info", "style.attempt_done", platform=platform, attempt=attempt,
                    word_count=word_count, ok=word_check["ok"],
                    risk=candidate_similarity.get("risk"))
            # 差得不多就别再赌下一轮了：重跑一轮整篇生成动辄几十上百秒，
            # 而后面的「续写补足 / 压缩」只补差额，又快又不会把已有内容推翻。
            if min_words * 0.7 <= word_count <= max_words * 1.3:
                app_log("info", "style.generate_early_exit", platform=platform, attempt=attempt,
                        count=word_count, min=min_words, max=max_words)
                _style_test_note("字数接近区间，跳过整篇重跑，转入定向修正")
                break
        _style_test_stage("verify", "字数与去重校验")
        if result is None:
            raise RuntimeError("风格调试生成失败" + (("：" + last_error) if last_error else ""))
        if not word_check.get("ok"):
            app_log("warn", "style.word_count_out_of_range", platform=platform, count=word_check.get("count"), min=min_words, max=max_words, attempts=attempts)
        if similarity.get("should_rewrite"):
            _style_test_stage("rewrite", "去重安全改写")
            _style_test_note("与参考正文重合度偏高，自动改写中…")
            rewrite_prompt = build_style_rewrite_prompts(platform, target_name, topic, style_prompt, reference_text, result, similarity)
            rewrite_raw = _run_llm([
                {"role": "system", "content": rewrite_prompt[0]},
                {"role": "user", "content": rewrite_prompt[1] + word_rule},
            ], max(0.45, temperature - 0.05), out_tokens)
            rewrite_obj = parse_glm_article_json(rewrite_raw, context="风格调试安全改写")
            new_content = rewrite_obj.get("content") or ""
            if isinstance(new_content, list):
                new_content = "\n\n".join(str(p).strip() for p in new_content if str(p).strip())
            result = {
                "title": str(rewrite_obj.get("title") or result.get("title") or topic).strip()[:60],
                "content": str(new_content or result.get("content") or "").strip(),
                "analysis": str(rewrite_obj.get("analysis") or result.get("analysis") or "").strip(),
            }
            assert_not_political_content(result, "风格调试改写结果")
            similarity = analyze_style_similarity(reference_text, result.get("content") or "")
            rewrite_applied = True
            final_count = count_style_output_words(result.get("content") or "")
            word_check = {
                **word_check,
                "count": final_count,
                "ok": min_words <= final_count <= max_words,
                "rewrite_applied": True,
            }
            if not word_check["ok"]:
                app_log("warn", "style.word_count_out_of_range_after_rewrite", platform=platform, count=final_count, min=min_words, max=max_words)
        # 字数定向修正：最多 5 轮有效修正，每轮都把实测字数和缺口重新喂给模型。
        # 只做一轮救不回来（实测 634 字扩写一次仍是 634 量级）；而且整篇重写常常又把长度
        # 压回去，所以第 2 轮起改成「只要增量段落」再本地追加，这样字数只增不减。
        # 空返回 / JSON 解析失败这种白跑不计入轮次（否则一次截断就白白吃掉一轮额度），
        # 但用 fix_calls 兜住总调用数，避免上游一直坏时死循环。
        fix_round = 0
        fix_calls = 0
        while not word_check.get("ok") and fix_round < 5 and fix_calls < 9:
            fix_calls += 1
            fix_count_before = word_check.get("count") or count_style_output_words(result.get("content") or "")
            if fix_count_before > max_words:
                fix_type = "compress"
            elif fix_round >= 1:
                fix_type = "append"
            else:
                fix_type = "expand"
            label = {"expand": "扩写", "compress": "压缩", "append": "续写补足"}[fix_type]
            _style_test_stage("wordfix", "字数定向修正（%s · 第 %s/5 轮）" % (label, fix_round + 1))
            try:
                fix_system, fix_user = build_style_word_fix_prompts(
                    platform, target_name, topic, style_prompt, reference_text,
                    result, fix_type, min_words, max_words,
                )
                # 追加模式下 content 只是增量段落，不能再套「正文必须 min~max 字」的规则
                fix_user_full = fix_user if fix_type == "append" else fix_user + word_rule
                fix_raw = _run_llm([
                    {"role": "system", "content": fix_system},
                    {"role": "user", "content": fix_user_full},
                ], max(0.4, temperature - 0.1), out_tokens)
                fix_obj = parse_glm_article_json(fix_raw, context="风格调试字数修正")
                new_content = fix_obj.get("content") or ""
                if isinstance(new_content, list):
                    new_content = "\n\n".join(str(p).strip() for p in new_content if str(p).strip())
                new_content = str(new_content or "").strip()
                if not new_content:
                    app_log("warn", "style.word_fix_empty", platform=platform, fix_round=fix_round + 1, fix_type=fix_type)
                    continue
                fix_round += 1
                # 整篇重写型修正（扩写/压缩）的兜底：改坏了不如留着原稿。
                # 2026-11-05 实测：175 字的微头条要求扩写，模型重写后只剩 88 字；
                # 505 字要求压缩，压到 331 字（下限 380）。这两种结果都比原稿差，
                # 继续往下跑只会把好稿子越修越坏，所以这一轮直接作废、改走续写。
                if fix_type != "append":
                    new_count = count_style_output_words(new_content)
                    regressed = (
                        (fix_type == "expand" and new_count <= fix_count_before)
                        or (fix_type == "compress" and new_count < min_words <= fix_count_before)
                    )
                    if regressed:
                        app_log("warn", "style.word_fix_regressed", platform=platform, fix_type=fix_type,
                                fix_round=fix_round, before=fix_count_before, after=new_count)
                        _style_test_note("第 %s 轮%s把稿子改坏了（%s→%s 字），作废，改用续写补足"
                                         % (fix_round, label, fix_count_before, new_count))
                        continue
                if fix_type == "append":
                    result = {
                        **result,
                        "content": (str(result.get("content") or "").rstrip() + "\n\n" + new_content).strip(),
                    }
                else:
                    result = {
                        "title": str(fix_obj.get("title") or result.get("title") or topic).strip()[:60],
                        "content": new_content,
                        "analysis": str(fix_obj.get("analysis") or result.get("analysis") or "").strip(),
                    }
                assert_not_political_content(result, "风格调试字数修正结果")
                final_count = count_style_output_words(result.get("content") or "")
                word_check = {
                    **word_check,
                    "count": final_count,
                    "ok": min_words <= final_count <= max_words,
                    "word_fix_applied": fix_type,
                    "word_fix_rounds": fix_round,
                    "word_fix_from": word_check.get("word_fix_from", fix_count_before),
                }
                if word_check["ok"]:
                    app_log("info", "style.word_count_fixed", platform=platform, count=final_count,
                            fix_type=fix_type, fix_round=fix_round, before=word_check.get("word_fix_from"))
                    _style_test_note("%s第 %s 轮后 %s 字，达标" % (label, fix_round, final_count))
                    similarity = analyze_style_similarity(reference_text, result.get("content") or "")
                    break
                app_log("warn", "style.word_count_still_out_of_range_after_fix", platform=platform,
                        count=final_count, min=min_words, max=max_words,
                        fix_type=fix_type, fix_round=fix_round)
                _style_test_note("%s第 %s 轮后 %s 字，仍不达标，继续修正" % (label, fix_round, final_count))
            except Exception as fix_exc:
                # 解析失败/上游报错：这一轮不算，直接重试
                app_log("warn", "style.word_fix_failed", platform=platform,
                        error=str(fix_exc), fix_round=fix_round + 1, fix_type=fix_type)
        result["word_count"] = word_check.get("count", count_style_output_words(result.get("content") or ""))
        result["word_count_ok"] = bool(word_check.get("ok"))
        result["word_range"] = {"min": min_words, "max": max_words}
        # 虚构痕迹自检：命中「我认识一个…」「有个朋友…」这类引入式编造时，把原句捞出来
        # 放进 result.fabrication，前端可以直接标给人看（不阻断，只提示）。
        _detect_fab = globals().get("detect_fabrication")
        fab_hits = _detect_fab(result.get("content") or "") if callable(_detect_fab) else []
        result["fabrication"] = fab_hits
        if fab_hits:
            app_log("warn", "style.fabrication_suspected", platform=platform, hits=len(fab_hits),
                    sample=fab_hits[0][:60])
        # 正文自动配图：定稿之后再配，避免字数修正把段落数改掉、插图位置错位
        if data.get("auto_images"):
            try:
                plan, paragraphs = plan_style_test_images(topic, result, want=data.get("image_count") or 2)
                result["paragraphs"] = paragraphs
                result["images"] = fetch_style_test_images(
                    plan,
                    engine=data.get("image_engine") or "bing",
                    paragraphs=paragraphs,
                    review=data.get("image_review") is not False,
                    topic=topic,
                    title=result.get("title") or "",
                )
                result["image_plan"] = plan
                if not plan:
                    result["image_error"] = "这篇正文没有能拍成照片又对得上的具体场景，已跳过配图"
                elif not result["images"]:
                    result["image_error"] = "搜到的图都没通过画面审核，已跳过配图"
                else:
                    _style_test_note("正文配图完成：%s 张" % len(result["images"]))
            except Exception as img_exc:
                app_log("warn", "style.auto_images_failed", platform=platform, error=str(img_exc))
                result["images"] = []
                result["image_error"] = str(img_exc)
        _style_test_stage("done", "生成完成")
        STYLE_TEST_PROGRESS["running"] = False
        elapsed_seconds = round(time.time() - run_started_at, 1)
        provider_used = run_provider or str(globals().get("GLM_PROVIDER") or "")
        model_used = run_model or str(globals().get("GLM_DEFAULT_MODEL") or "")
        images_used = result.get("images") if isinstance(result.get("images"), list) else []
        meta = {
            "topic": topic,
            "category": category,
            "sub": sub,
            "category_label": (category + " · " + sub) if (category and sub) else (category or sub or topic),
            "provider": provider_used,
            "model": model_used,
            "model_label": (
                (run_provider + " · " + run_model) if (run_provider and run_model)
                else (("默认链路 · " + model_used) if model_used else "默认链路")
            ),
            "model_custom": bool(run_provider or run_model),
            "elapsed": elapsed_seconds,
            "attempts": len(attempts),
            "images": len(images_used),
            "word_min": min_words,
            "word_max": max_words,
            "word_ok": bool(word_check.get("ok")),
        }
        app_log("info", "style.run_finished", platform=platform, elapsed=elapsed_seconds,
                word_count=word_check.get("count"), attempts=meta["attempts"],
                images=meta["images"], model=meta["model_label"], ok=meta["word_ok"])
        payload = {
            "ok": True,
            "platform": platform,
            "platform_label": target_name,
            "meta": meta,
            "profile": profile,
            "template": {
                "url": template_url,
                "used_chars": len(reference_text),
                "preview": reference_text[:300],
                "source_text": (fetched.get("text") or "")[:3000],
                "manual_text": template_text[:3000],
                "reference_text": reference_text,
            },
            "result": result,
            "similarity": similarity,
            "word_check": word_check,
            "prompt": last_sent,
            "trace": list(STYLE_TEST_PROGRESS["steps"]),
        }
        _style_test_note("生成完成 · 总耗时 %s 秒 · 正文 %s 字" % (elapsed_seconds, meta.get("word_count") or word_check.get("count") or 0))
        # 存入生成历史（裁剪版，供回放与选题中心「预生成直用」）
        payload["_ts"] = time.time()
        hist = _style_history_load()
        hist.insert(0, _style_history_entry(payload))
        _style_history_save(hist)
        STYLE_TEST_LAST.update({"payload": payload, "error": "", "ts": time.time()})
        return jsonify(payload)
    except RuntimeError as exc:
        STYLE_TEST_PROGRESS["running"] = False
        STYLE_TEST_PROGRESS["stage"] = "error"
        STYLE_TEST_LAST.update({"payload": None, "error": str(exc), "ts": time.time()})
        status = 400 if "禁止生成或发布" in str(exc) or "模板链接" in str(exc) or "测试主题" in str(exc) else 500
        app_log("error" if status >= 500 else "warn", "style.test_failed", platform=platform, error=str(exc))
        try:
            _mins, _maxs, _att = int(min_words), int(max_words), len(attempts)
        except Exception:
            _mins, _maxs, _att = 0, 0, 0
        _style_history_add_failed(
            platform, hotspot_publish_platform_name(platform), topic, category, sub,
            run_provider, run_model, time.time() - run_started_at, exc,
            STYLE_TEST_PROGRESS.get("stage_label") or STYLE_TEST_PROGRESS.get("stage") or "",
            _mins, _maxs, _att)
        return jsonify({"detail": str(exc), "blocked": "禁止生成或发布" in str(exc)}), status
    except Exception as exc:
        # 非 RuntimeError 也要把 running 落下来，否则前端「回到页面续上进度」会一直转
        STYLE_TEST_PROGRESS["running"] = False
        STYLE_TEST_PROGRESS["stage"] = "error"
        STYLE_TEST_LAST.update({"payload": None, "error": str(exc), "ts": time.time()})
        app_log("error", "style.test_crashed", platform=platform, error=str(exc))
        try:
            _mins, _maxs, _att = int(min_words), int(max_words), len(attempts)
        except Exception:
            _mins, _maxs, _att = 0, 0, 0
        _style_history_add_failed(
            platform, hotspot_publish_platform_name(platform), topic, category, sub,
            run_provider, run_model, time.time() - run_started_at, exc,
            STYLE_TEST_PROGRESS.get("stage_label") or STYLE_TEST_PROGRESS.get("stage") or "",
            _mins, _maxs, _att)
        return jsonify({"detail": "生成异常：" + str(exc)}), 500


@app.route("/api/hotspots/fetch", methods=["POST"])
def fetch_hotspots():
    t = threading.Thread(target=_do_fetch_hotspots, daemon=True)
    t.start()
    return jsonify({"ok": True, "msg": "热点抓取已启动"})


# ── 风格中心「选主题」：内置选题树（大类 → 细分），细分写成能直接当文章主题的短句 ──
# 想加方向就往这里补；细分越具体，生成越不容易写成泛泛而谈的综述。
STYLE_TOPIC_TREE = [
    ("科技数码", ["AI 大模型走进日常", "手机新品与体验", "电脑硬件与显卡", "智能家居实测", "互联网大厂动态", "开源与开发者工具"]),
    ("财经商业", ["宏观经济与政策解读", "股市与基金观察", "创业与融资案例", "消费品牌与新零售", "行业变迁与机会", "房地产与房价走势"]),
    ("社会民生", ["就业与收入变化", "教育与升学政策", "医疗与养老", "城市生活观察", "生育与育儿成本", "法律与消费者权益"]),
    ("汽车出行", ["新能源车与续航", "智能驾驶进展", "购车与用车经验", "油价与出行成本", "交通出行新方式"]),
    ("健康养生", ["慢病管理与用药", "睡眠与情绪调节", "运动健身方法", "饮食营养搭配", "体检与就医指南"]),
    ("职场成长", ["求职与面试技巧", "副业与增收", "技能提升路径", "管理与协作思维", "远程办公实践"]),
    ("家居生活", ["装修与改造记录", "收纳与清洁技巧", "厨房与美食", "好物测评分享", "宠物日常"]),
    ("文娱体育", ["影视剧集点评", "游戏行业动态", "读书与写作", "体育赛事观察", "旅行与户外"]),
]


@app.route("/api/style/topics", methods=["GET"])
def style_topics_api():
    """风格中心选题树：前端「先选大类、再选细分」的数据源。"""
    return jsonify({"ok": True, "categories": [
        {"name": name, "subs": list(subs)} for name, subs in STYLE_TOPIC_TREE
    ]})


@app.route("/api/style/history", methods=["GET"])
def style_history_list_api():
    """生成历史列表（裁剪版，不含正文；点开单条时用 /api/style/history/item 取全量）。"""
    brief = []
    for it in _style_history_load():
        m = it.get("meta") or {}
        r = it.get("result") or {}
        wc = it.get("word_check") or {}
        brief.append({
            "ts": it.get("ts"),
            "platform": it.get("platform"),
            "platform_label": it.get("platform_label"),
            "title": r.get("title") or m.get("topic") or "",
            "failed": bool(it.get("failed")),
            "error": it.get("error") or "",
            "stage_label": it.get("stage_label") or "",
            "word_count": r.get("word_count") or wc.get("count") or 0,
            "word_ok": wc.get("ok", r.get("word_count_ok")),
            "category": m.get("category"),
            "sub": m.get("sub"),
            "category_label": m.get("category_label"),
            "model_label": m.get("model_label"),
            "queued_at": it.get("queued_at"),
            "queue_id": it.get("queue_id"),
            "queue_ids": it.get("queue_ids") or [],
            "queued_platforms": it.get("queued_platforms") or [],
            "queued_platform": it.get("queued_platform"),
            "queued_platform_label": it.get("queued_platform_label"),
            "published_at": it.get("published_at"),
            "published_platforms": it.get("published_platforms") or [],
            "published_platform_ids": it.get("published_platform_ids") or [],
            "publish_failed": it.get("publish_failed") or [],
            "publish_pending": it.get("publish_pending") or [],
            "scheduled_at": it.get("scheduled_at"),
            "scheduled_at_text": it.get("scheduled_at_text"),
            "scheduled_queue_ids": it.get("scheduled_queue_ids") or [],
            "scheduled_platforms": it.get("scheduled_platforms") or [],
            "elapsed": m.get("elapsed"),
            "images": m.get("images"),
        })
    return jsonify({"ok": True, "items": brief})


@app.route("/api/style/history/unqueue", methods=["POST"])
def style_history_unqueue_api():
    """撤出入队：仅当那篇还没发出去（status='drafted'）才允许，已发布的撤不了。

    多平台入队后一条历史挂着好几条队列行，这里逐条撤（发出去/正在发的跳过）。
    """
    data = request.get_json(silent=True) or {}
    try:
        ts = float(data.get("ts") or 0)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "detail": "ts 非法"}), 400
    hist = _style_history_load()
    item = None
    for it in hist:
        if abs(float(it.get("ts") or 0) - ts) < 0.001:
            item = it
            break
    if item is None:
        return jsonify({"ok": False, "detail": "这条历史不存在或已被清理"}), 404
    qids = []
    for raw in (item.get("queue_ids") or []):
        try:
            qids.append(int(raw))
        except (TypeError, ValueError):
            continue
    if not qids and item.get("queue_id"):
        try:
            qids.append(int(item.get("queue_id")))
        except (TypeError, ValueError):
            qids = []
    if not qids:
        return jsonify({"ok": False, "detail": "这条没有入队记录"}), 400
    dropped = 0
    for qid in qids:
        if discard_drafted_row(qid, reason="生成历史撤出入队"):
            dropped += 1
    if not dropped:
        return jsonify({"ok": False, "detail": "这篇已经发出去或正在发，撤不回来了"}), 400
    for k in ("queued_at", "queue_id", "queue_ids", "queued_platform",
              "queued_platform_label", "queued_platforms"):
        item.pop(k, None)
    # 一篇都没发出去（全是未登录/临时故障被撤掉）→ 连发布结果也一起清掉，
    # 别让界面上留着「待发 · 微信公众号」的痕迹；真发出去过的保留结果
    item.pop("publish_pending", None)
    if not (item.get("published_platforms") or []):
        for k in ("published_at", "published_platforms", "published_platform_ids", "publish_failed"):
            item.pop(k, None)
    _style_history_save(hist)
    app_log("info", "style.unenqueued", queue_ids=qids, dropped=dropped, history_ts=ts)
    detail = "已撤出队列，这篇不会自动发布了"
    if dropped < len(qids):
        detail += "（%d 个平台已经发出去，撤不回来）" % (len(qids) - dropped)
    return jsonify({"ok": True, "detail": detail, "dropped": dropped})


@app.route("/api/style/model-stats", methods=["GET"])
def style_model_stats_api():
    """按模型聚合生成历史：历次字数 + 平均耗时，给「选模型」下拉做选型参考。

    key 与前端下拉的 value 对齐：显式选过模型 = "provider||model"；没选过 = "default"（应用当前配置）。
    """
    rows = {}
    for it in _style_history_load():
        m = it.get("meta") or {}
        r = it.get("result") or {}
        wc = r.get("word_count") or (it.get("word_check") or {}).get("count") or 0
        try:
            wc = int(wc or 0)
        except (TypeError, ValueError):
            wc = 0
        try:
            elapsed = round(float(m.get("elapsed") or 0), 1)
        except (TypeError, ValueError):
            elapsed = 0.0
        prov = str(m.get("provider") or "")
        model = str(m.get("model") or "")
        key = (prov + "||" + model) if (m.get("model_custom") and prov and model) else "default"
        row = rows.setdefault(key, {"runs": 0, "fails": 0, "words": [], "elapsed": [], "model_label": m.get("model_label")})
        if it.get("failed"):
            # 失败的不参与字数/耗时均值（时长会被超时拉长），单独计一次「失败」
            row["fails"] += 1
            continue
        row["runs"] += 1
        if wc > 0:
            row["words"].append(wc)
        if elapsed > 0:
            row["elapsed"].append(elapsed)
    out = {}
    for key, row in rows.items():
        words = row["words"][:8]   # 历史本身新的在前 → 这里就是「最近 8 次」
        el = row["elapsed"][:20]
        out[key] = {
            "runs": row["runs"],
            "fails": row["fails"],
            "words": words,
            "avg_words": round(sum(words) / len(words)) if words else 0,
            "min_words": min(words) if words else 0,
            "max_words": max(words) if words else 0,
            "avg_elapsed": round(sum(el) / len(el), 1) if el else 0,
            "model_label": row["model_label"],
        }
    return jsonify({"ok": True, "default": out.pop("default", None), "models": out})


@app.route("/api/style/history/item", methods=["GET"])
def style_history_item_api():
    try:
        ts = float(request.args.get("ts") or 0)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "detail": "ts 非法"}), 400
    for it in _style_history_load():
        if abs(float(it.get("ts") or 0) - ts) < 0.001:
            return jsonify({"ok": True, "item": it})
    return jsonify({"ok": False, "detail": "历史条目不存在或已被清理"}), 404


@app.route("/api/style/history", methods=["DELETE"])
def style_history_delete_api():
    data = request.get_json(silent=True) or {}
    if data.get("ts") is None:
        _style_history_save([])
        return jsonify({"ok": True, "cleared": "all"})
    try:
        ts = float(data.get("ts"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "detail": "ts 非法"}), 400
    items = [it for it in _style_history_load() if abs(float(it.get("ts") or 0) - ts) > 0.001]
    _style_history_save(items)
    return jsonify({"ok": True, "cleared": "one", "left": len(items)})


# 「立即发布」的后台线程互斥：浏览器链路一次只能跑一个，别让两篇同时抢 Chrome
STYLE_PUBLISH_RUN = {"running": False, "history_ts": 0}


def _style_history_pick(hist, ts):
    for it in hist:
        try:
            if abs(float(it.get("ts") or 0) - ts) < 0.001:
                return it
        except (TypeError, ValueError):
            continue
    return None


def _style_history_platforms(raw):
    """前端传来的平台数组 → 去重 + 只留受支持的发布平台（顺序按前端给的）。"""
    out = []
    for p in (raw or []):
        p = str(p or "").strip()
        if p and p in HOTSPOT_PUBLISH_PLATFORMS and p not in out:
            out.append(p)
    return out


def _style_history_publishable(data, allow_queued=False, allow_scheduled=False):
    """「入队」和「立即发布」共用的前置校验。

    返回 (ctx, err)：err 非空时直接原样回给前端；ctx 带 hist/item/ts/platforms/audit。
    自检在这里做一次（和成稿阶段同一套），宁可现在拦下来，也别等真发时在浏览器里炸。
    """
    try:
        ts = float(data.get("ts") or 0)
    except (TypeError, ValueError):
        return None, (jsonify({"ok": False, "detail": "ts 非法"}), 400)
    platforms = _style_history_platforms(
        data.get("platforms") or ([data.get("platform")] if data.get("platform") else []))
    hist = _style_history_load()
    item = _style_history_pick(hist, ts)
    if item is None:
        return None, (jsonify({"ok": False, "detail": "这条历史不存在或已被清理，刷新后再试"}), 404)
    if item.get("failed"):
        return None, (jsonify({"ok": False, "detail": "失败记录没有正文，不能发布"}), 400)
    result = item.get("result") or {}
    title = str(result.get("title") or "").strip()
    content = str(result.get("content") or "").strip()
    if not title or not content:
        return None, (jsonify({"ok": False, "detail": "这条历史没有正文，不能发布"}), 400)
    if not platforms:
        platforms = _style_history_platforms([item.get("platform")])
    if not platforms:
        return None, (jsonify({"ok": False, "detail": "没有可用的发布平台，先在上面勾一个"}), 400)
    if item.get("queued_at") and not allow_queued:
        labels = "、".join(x.get("label") or x.get("platform") or ""
                          for x in (item.get("queued_platforms") or [])) \
                 or item.get("queued_platform_label") or ""
        return None, (jsonify({"ok": False,
                               "detail": "这篇已经入过队了（%s · #%s）；要换平台重发，先点「撤出」再操作，免得重复建稿"
                                         % (labels, item.get("queue_id") or "?")}), 409)
    if item.get("scheduled_at") and not (allow_queued or allow_scheduled):
        return None, (jsonify({"ok": False,
                               "detail": "这篇已经定在 %s 定时发布了；要改时间或改成马上发，先点「取消定时」"
                                         % (item.get("scheduled_at_text") or "")}), 409)
    audit = audit_article_before_publish({"title": title, "content": content}, "生成历史发布前自检")
    if not audit.get("passed"):
        detail = "；".join(audit.get("errors") or []) or "未通过发布前自检"
        app_log("warn", "style.history_audit_failed", platforms=platforms, detail=detail[:300])
        return None, (jsonify({"ok": False, "detail": "自检不通过：" + detail, "audit": audit}), 400)
    return {"hist": hist, "item": item, "ts": ts, "platforms": platforms, "audit": audit}, None


def _style_history_make_rows(ts, item, platforms, audit, at=None):
    """给一条生成历史建「每个平台一条」的待发队列行，共用同一篇 articles 正文。

    入队和立即发布都走这里，唯一差别是建完之后等定时任务，还是马上发。
    at：给了就是「定时发布」——行先落成 status='scheduled' + scheduled_at，
        到点由 _style_schedule_loop 翻成 drafted 再发（到点前不会被动发出去）。
    返回 [(platform, queue_id, article_id), ...]
    """
    result = item.get("result") or {}
    title = str(result.get("title") or "").strip()
    content = str(result.get("content") or "").strip()
    plain = re.sub(r"<[^>]+>", " ", content)
    plain = re.sub(r"\s+", " ", plain).strip()
    rows = []
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO hotspots (title, platform, heat_score, url) VALUES (?, 'pregen', 0, '')",
            (title,))
        hotspot_id = cur.lastrowid
        a = conn.execute("INSERT INTO articles (title, content, summary) VALUES (?,?,?)",
                         (title, content, plain[:120]))
        article_id = a.lastrowid
        for platform in platforms:
            q = conn.execute(
                "INSERT INTO hotspot_publish_queue (hotspot_id, target_platform, style_key, risk_level, status)"
                " VALUES (?,?,?,?, 'drafting')",
                (hotspot_id, platform, normalize_style_key(platform, None), DEFAULT_RISK_LEVEL))
            rows.append((platform, q.lastrowid, article_id))
        conn.commit()
    # 直接标成 drafted（跳过 drafting 期间的模型调用），定时/手动发布都能捡起来；
    # 定时发布先落 scheduled，到点再由调度线程改回 drafted
    final_status = "scheduled" if at else "drafted"
    for platform, queue_id, article_id in rows:
        mark_hotspot_queue_status(queue_id, final_status, article_id=article_id,
                                  finished=(final_status == "drafted"),
                                  result={"stage": final_status, "source": "style_history",
                                          "history_ts": ts, "audit": audit,
                                          **({"scheduled_at": at} if at else {})})
        if at:
            with get_db() as conn:
                conn.execute("UPDATE hotspot_publish_queue SET scheduled_at=? WHERE id=?",
                             (at, queue_id))
                conn.commit()
    return rows


def _style_history_mark_queued(item, rows):
    item["queued_at"] = time.time()
    item["queue_id"] = rows[0][1]
    item["queue_ids"] = [q for _p, q, _a in rows]
    item["queued_platform"] = rows[0][0]
    item["queued_platform_label"] = hotspot_publish_platform_name(rows[0][0])
    item["queued_platforms"] = [{"platform": p, "label": hotspot_publish_platform_name(p),
                                 "queue_id": q} for p, q, _a in rows]


# ── 定时发布 ──────────────────────────────────────────────────────────────────
# 队列行先落 status='scheduled' + scheduled_at，到点由 _style_schedule_loop 翻成
# drafted 再走「立即发布」同一条链路。到点前这些行不会被 dp_drafted_rows 捡走，
# 所以不会被每日流水线提前发出去。
STYLE_SCHEDULE_MIN_AHEAD = 60          # 至少要定在 1 分钟后
STYLE_SCHEDULE_MAX_DAYS = 60           # 最远 60 天
STYLE_SCHEDULE_KEYS = ("scheduled_at", "scheduled_at_text", "scheduled_queue_ids",
                       "scheduled_platforms")


def _style_sched_parse_at(raw):
    """前端 datetime-local（'2026-10-20T09:00'）或 epoch → (epoch, 'YYYY-MM-DD HH:MM:SS')。"""
    if raw in (None, ""):
        return None, None
    text = str(raw).strip().replace("T", " ")
    if len(text) == 16:
        text += ":00"
    try:
        dt = datetime.datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        try:
            seconds = float(raw)
        except (TypeError, ValueError):
            return None, None
        return seconds, datetime.datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M:%S")
    return dt.timestamp(), dt.strftime("%Y-%m-%d %H:%M:%S")


def _style_sched_clear(item):
    for k in STYLE_SCHEDULE_KEYS:
        item.pop(k, None)


def _style_schedule_tick():
    """看一眼有没有到点的定时行；有就翻成待发并立刻起发布线程。"""
    now_text = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, target_platform, result_json FROM hotspot_publish_queue"
            " WHERE status='scheduled' AND scheduled_at IS NOT NULL AND scheduled_at<=?"
            " ORDER BY id ASC", (now_text,)).fetchall()
    if not rows:
        return
    if DP_RUN.get("publishing") or STYLE_PUBLISH_RUN["running"]:
        return   # 手上正发着别的，等下一轮再看（行还是 scheduled，不会丢）
    groups = {}
    for row in rows:
        try:
            meta = json.loads(row["result_json"] or "{}")
        except (TypeError, ValueError):
            meta = {}
        try:
            ts = float(meta.get("history_ts") or 0)
        except (TypeError, ValueError):
            ts = 0.0
        if ts <= 0:
            mark_hotspot_queue_status(int(row["id"]), "failed", finished=True,
                                      error_msg="定时行缺少 history_ts，无法定位到历史记录")
            continue
        groups.setdefault(ts, []).append(row)
    for ts, items in groups.items():
        queue_ids = [int(r["id"]) for r in items]
        platforms = []
        for r in items:
            if r["target_platform"] not in platforms:
                platforms.append(r["target_platform"])
        for qid in queue_ids:
            mark_hotspot_queue_status(qid, "drafted")
            with get_db() as conn:
                conn.execute("UPDATE hotspot_publish_queue SET scheduled_at=NULL WHERE id=?", (qid,))
                conn.commit()
        STYLE_PUBLISH_RUN.update({"running": True, "history_ts": ts})
        app_log("info", "style.schedule_fire", history_ts=ts, queue_ids=queue_ids,
                platforms=platforms, at=now_text)
        threading.Thread(target=_style_history_publish_thread, args=(ts, queue_ids, platforms),
                         daemon=True, name="style-schedule-publish").start()
        break   # 一次只起一组，剩下的下一轮再说（发布是串行的）


def _style_schedule_loop():
    while True:
        try:
            _style_schedule_tick()
        except Exception as exc:  # noqa: BLE001
            app_log("error", "style.schedule_loop_error", error=str(exc)[:300])
        time.sleep(20)


def start_style_schedule_scheduler():
    threading.Thread(target=_style_schedule_loop, daemon=True, name="style-schedule").start()
    app_log("info", "style.schedule_scheduler_started")


def _style_history_publish_thread(ts, queue_ids, platforms):
    """后台串行发布这几条队列行，跑完把结果回写到那条生成历史上。"""
    stats = None
    try:
        stats = _dp_try_publish(platforms=platforms, manual=True, only_queue_ids=queue_ids)
    except Exception as exc:  # noqa: BLE001
        app_log("error", "style.publish_now_error", error=str(exc)[:300])
    finally:
        STYLE_PUBLISH_RUN.update({"running": False, "history_ts": 0})
    # 🔴 这四个列表必须一直是四个：多写一个 [] 就 unpack 报错，发布结果永远回写不到历史行
    ok_labels, ok_platforms, fail_items, pending_labels = [], [], [], []
    if stats:
        for d in (stats.get("details") or []):
            p = d.get("platform") or ""
            label = hotspot_publish_platform_name(p)
            action = d.get("action")
            if action == "published":
                ok_labels.append(label)
                if p and p not in ok_platforms:
                    ok_platforms.append(p)
            elif action == "failed":
                fail_items.append({"platform": p, "label": label,
                                   "reason": str(d.get("reason") or "")[:160]})
            elif action == "deferred":
                # 临时故障：稿子已退回待发，下一轮会自动重试
                pending_labels.append(label)
        # 登录态掉了：队列行还留着，扫完码再点一次「立即发布」还能发
        pending_labels += [hotspot_publish_platform_name(p) for p in (stats.get("login_skipped") or [])]
        # 一个平台都没进 details（平台名不认识 / 队列行被别处清掉了）：别假装发完了
        if not (stats.get("details") or []) and not pending_labels:
            pending_labels = [hotspot_publish_platform_name(p) for p in platforms]
    else:
        pending_labels = [hotspot_publish_platform_name(p) for p in platforms]
    hist = _style_history_load()
    item = _style_history_pick(hist, ts)
    if item is not None:
        item["published_at"] = time.time()
        item["published_platforms"] = ok_labels
        item["published_platform_ids"] = ok_platforms
        item["publish_failed"] = fail_items
        item["publish_pending"] = pending_labels
        # 定时那一轮已经跑过了，定时标记清掉，行上别还挂着「定时 09:00」
        _style_sched_clear(item)
        # 已经发出去的队列行不该再算「待发」：撤出按钮点了只会报「已经发出去」。
        # 全发完就把 queued_* 标记清掉；还剩没发的（未登录/临时失败）就只留这几条 id。
        ok_qids = set()
        for d in ((stats or {}).get("details") or []):
            if d.get("action") == "published" and d.get("queue_id"):
                try:
                    ok_qids.add(int(d.get("queue_id")))
                except (TypeError, ValueError):
                    continue
        left = []
        for qid in (item.get("queue_ids") or []):
            try:
                if int(qid) not in ok_qids:
                    left.append(int(qid))
            except (TypeError, ValueError):
                continue
        if left:
            item["queue_ids"] = left
            item["queue_id"] = left[0]
        else:
            for k in ("queued_at", "queue_id", "queue_ids", "queued_platform",
                      "queued_platform_label", "queued_platforms"):
                item.pop(k, None)
        _style_history_save(hist)
    app_log("info", "style.publish_now_done", history_ts=ts, ok=ok_labels,
            failed=[f.get("label") for f in fail_items], pending=pending_labels)


@app.route("/api/style/history/enqueue", methods=["POST"])
def style_history_enqueue_api():
    """把一条生成历史（已写好的草稿）直接塞进发布队列（可多平台）。

    入队后走的是和「每日流水线成稿」完全相同的存稿状态（status='drafted'），
    所以下次手动发布、以及定时任务那一轮，都会直接发这篇，不再现场调模型生成。
    """
    data = request.get_json(silent=True) or {}
    ctx, err = _style_history_publishable(data)
    if err:
        return err
    hist, item, ts = ctx["hist"], ctx["item"], ctx["ts"]
    platforms, audit = ctx["platforms"], ctx["audit"]
    try:
        rows = _style_history_make_rows(ts, item, platforms, audit)
        _style_history_mark_queued(item, rows)
        _style_history_save(hist)
    except Exception as exc:  # noqa: BLE001
        app_log("error", "style.enqueue_failed", error=str(exc)[:300])
        return jsonify({"ok": False, "detail": "入队失败：" + str(exc)}), 500
    labels = "、".join(hotspot_publish_platform_name(p) for p in platforms)
    app_log("info", "style.enqueued", queue_ids=[q for _p, q, _a in rows],
            platforms=platforms, history_ts=ts)
    return jsonify({"ok": True, "queue_id": rows[0][1], "queue_ids": [q for _p, q, _a in rows],
                    "article_id": rows[0][2], "platforms": platforms,
                    "platform_labels": [hotspot_publish_platform_name(p) for p in platforms],
                    "detail": "已入队（%s）：下次发布（含定时任务）直接发这篇" % labels})


@app.route("/api/style/history/publish-now", methods=["POST"])
def style_history_publish_now_api():
    """立即发布：把这条生成历史立刻发到勾选的平台，不等定时任务。

    和「入队」共用建行逻辑（每平台一条 drafted 队列行、共用同一篇正文），
    建完开后台线程按平台串行发；进度写进「发布进度」面板，跑完把结果回写到历史行。
    """
    if STYLE_PUBLISH_RUN["running"] or DP_RUN.get("publishing"):
        return jsonify({"ok": False, "detail": "已有发布任务在跑，等这轮结束再点"}), 409
    data = request.get_json(silent=True) or {}
    ctx, err = _style_history_publishable(data)
    if err:
        return err
    hist, item, ts = ctx["hist"], ctx["item"], ctx["ts"]
    platforms, audit = ctx["platforms"], ctx["audit"]
    try:
        rows = _style_history_make_rows(ts, item, platforms, audit)
        _style_history_mark_queued(item, rows)
        # 上一轮的结果先清掉，等这一轮跑完再回写（否则界面还挂着旧的「已发布」）
        for k in ("published_at", "published_platforms", "published_platform_ids",
                  "publish_failed", "publish_pending"):
            item.pop(k, None)
        _style_history_save(hist)
    except Exception as exc:  # noqa: BLE001
        app_log("error", "style.publish_now_failed", error=str(exc)[:300])
        return jsonify({"ok": False, "detail": "建发布任务失败：" + str(exc)}), 500
    queue_ids = [q for _p, q, _a in rows]
    STYLE_PUBLISH_RUN.update({"running": True, "history_ts": ts})
    threading.Thread(target=_style_history_publish_thread,
                     args=(ts, queue_ids, platforms), daemon=True).start()
    labels = "、".join(hotspot_publish_platform_name(p) for p in platforms)
    app_log("info", "style.publish_now", queue_ids=queue_ids, platforms=platforms, history_ts=ts)
    return jsonify({"ok": True, "started": True, "queue_ids": queue_ids,
                    "platforms": platforms,
                    "platform_labels": [hotspot_publish_platform_name(p) for p in platforms],
                    "detail": "已开始发布（%s）：进度看下方「发布进度」，跑完这行会显示结果" % labels})


@app.route("/api/style/history/schedule", methods=["POST"])
def style_history_schedule_api():
    """定时发布：把这些平台的行先排进队列（status='scheduled'），到点自动发。

    和「入队」的差别只有一个：入队是「等下一次发布窗口」，定时是「到点就发」。
    """
    data = request.get_json(silent=True) or {}
    at_epoch, at_text = _style_sched_parse_at(data.get("at"))
    if at_text is None:
        return jsonify({"ok": False, "detail": "时间没看懂，重新选一下（例如 2026-10-20 09:00）"}), 400
    now = time.time()
    if at_epoch < now + STYLE_SCHEDULE_MIN_AHEAD:
        return jsonify({"ok": False, "detail": "定时时间得在 1 分钟之后，太近还不如直接点「立即发布」"}), 400
    if at_epoch > now + STYLE_SCHEDULE_MAX_DAYS * 86400:
        return jsonify({"ok": False, "detail": "最远只能定到 %d 天后" % STYLE_SCHEDULE_MAX_DAYS}), 400
    ctx, err = _style_history_publishable(data, allow_scheduled=True)
    if err:
        return err
    hist, item, ts = ctx["hist"], ctx["item"], ctx["ts"]
    platforms, audit = ctx["platforms"], ctx["audit"]
    # 已经定过时间的再点一次就是「改时间」：先把旧的定时行作废，别留两条抢着发
    old_qids = [q for q in (item.get("scheduled_queue_ids") or []) if str(q).isdigit()]
    if old_qids:
        with get_db() as conn:
            for qid in old_qids:
                conn.execute(
                    "UPDATE hotspot_publish_queue SET status='discarded', scheduled_at=NULL,"
                    " error_msg=?, finished_at=datetime('now','localtime')"
                    " WHERE id=? AND status='scheduled'",
                    ("改定时时间，旧计划作废", int(qid)))
            conn.commit()
        _style_sched_clear(item)
    try:
        rows = _style_history_make_rows(ts, item, platforms, audit, at=at_text)
        item["scheduled_at"] = at_epoch
        item["scheduled_at_text"] = at_text
        item["scheduled_queue_ids"] = [q for _p, q, _a in rows]
        item["scheduled_platforms"] = [{"platform": p, "label": hotspot_publish_platform_name(p),
                                       "queue_id": q} for p, q, _a in rows]
        # 上一轮的结果先清掉，等真发出去再回写（否则界面还挂着旧的「已发布」）
        for k in ("published_at", "published_platforms", "published_platform_ids",
                  "publish_failed", "publish_pending"):
            item.pop(k, None)
        _style_history_save(hist)
    except Exception as exc:  # noqa: BLE001
        app_log("error", "style.schedule_failed", error=str(exc)[:300])
        return jsonify({"ok": False, "detail": "定时失败：" + str(exc)}), 500
    labels = "、".join(hotspot_publish_platform_name(p) for p in platforms)
    app_log("info", "style.scheduled", history_ts=ts, at=at_text, platforms=platforms,
            queue_ids=[q for _p, q, _a in rows])
    return jsonify({"ok": True, "at": at_text, "scheduled_at": at_epoch,
                    "queue_ids": [q for _p, q, _a in rows],
                    "platforms": platforms,
                    "platform_labels": [hotspot_publish_platform_name(p) for p in platforms],
                    "detail": "已定在 %s 发到 %s；到点自动发，期间可以点「取消定时」" % (at_text, labels)})


@app.route("/api/style/history/schedule/cancel", methods=["POST"])
def style_history_schedule_cancel_api():
    """取消定时：只作废还没到点、还没发出去的那几条行。"""
    data = request.get_json(silent=True) or {}
    try:
        ts = float(data.get("ts") or 0)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "detail": "ts 非法"}), 400
    hist = _style_history_load()
    item = _style_history_pick(hist, ts)
    if item is None:
        return jsonify({"ok": False, "detail": "这条历史不存在或已被清理"}), 404
    qids = [q for q in (item.get("scheduled_queue_ids") or []) if str(q).isdigit()]
    dropped = 0
    with get_db() as conn:
        for qid in qids:
            cur = conn.execute(
                "UPDATE hotspot_publish_queue SET status='discarded', scheduled_at=NULL,"
                " error_msg=?, finished_at=datetime('now','localtime')"
                " WHERE id=? AND status='scheduled'",
                ("用户取消定时发布", int(qid)))
            dropped += cur.rowcount
        conn.commit()
    _style_sched_clear(item)
    _style_history_save(hist)
    app_log("info", "style.schedule_cancelled", history_ts=ts, queue_ids=qids, dropped=dropped)
    if not dropped:
        return jsonify({"ok": True, "detail": "已经到点开始发了，取消不了（看下面的发布进度）",
                        "dropped": 0})
    return jsonify({"ok": True, "detail": "已取消定时，这篇不会再自动发", "dropped": dropped})


# ── 平台统一配置（LLM 收口）：读取工作台渠道池，并把所选 渠道+模型 经工作台收口接口下发 ──
# 🔴 这行以前被上一行注释「吞」了（注释文本和赋值挤在同一行）→ WORKBENCH_LLM_API 从未定义，
#    模型下拉只剩「默认（应用当前配置）」一项、保存也永远 500。注释和赋值必须分行。
WORKBENCH_LLM_API = "http://127.0.0.1:58990/api/setting/llm"


@app.route("/api/settings/platform", methods=["GET"])
def platform_llm_view():
    """读取工作台的供应商池与本应用的收口分配。"""
    try:
        resp = requests.get(WORKBENCH_LLM_API, timeout=8)
        data = resp.json()
    except Exception as exc:
        return jsonify({"ok": False, "error": "工作台接口不可达: %s" % exc})
    providers = [{"name": p.get("name"), "models": [m.get("name") for m in p.get("models", [])]}
                 for p in data.get("providers", [])]
    return jsonify({"ok": True, "providers": providers,
                    "assignment": data.get("apps", {}).get("media", {}),
                    "labels": data.get("app_labels", {})})


@app.route("/api/settings/platform", methods=["POST"])
def platform_llm_apply():
    """把所选 渠道+模型 经工作台收口接口下发（写库 + 热应用到本进程）。"""
    data = request.get_json() or {}
    provider = str(data.get("provider") or "").strip()
    model = str(data.get("model") or "").strip()
    if not provider or not model:
        return jsonify({"ok": False, "error": "缺少 provider 或 model"})
    try:
        resp = requests.post(WORKBENCH_LLM_API + "/app", timeout=20,
                             json={"app": "media", "provider": provider, "model": model})
        return jsonify(resp.json())
    except Exception as exc:
        return jsonify({"ok": False, "error": "工作台接口不可达: %s" % exc})
