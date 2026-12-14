# -*- coding: utf-8 -*-
# 抓取任务中心：全局单并发队列 + 任务接口 + 定时任务。
# 由 backend/server.py 在 discovery.py 之后加载（共享同一个命名空间）。

import hashlib
import ipaddress
import queue
import random
import re
import threading
import urllib.parse
import urllib.request


TASK_QUEUE = queue.Queue(maxsize=int(os.environ.get("TASK_QUEUE_MAX", "50")))
_TASK_QUEUE_LOCK = threading.Lock()
_TASK_WORKER_LOCK = threading.Lock()
_TASK_WORKER_STARTED = False
_TASK_PERSIST_TS = {}
_TASK_STATUS_MAP = {
    "queued": "queued",
    "running": "running",
    "stopping": "running",
    "done": "succeeded",
    "error": "failed",
    "stopped": "canceled",
}


# ── 任务落库 ────────────────────────────────────────────────────────────────
def _task_payload_from_job(job):
    """把内存 job 快照转成 scrape_tasks 行字段。"""
    job = job or {}
    progress = job.get("progress") or []
    stage = ""
    stage_label = ""
    percent = 0
    for step in progress:
        if not isinstance(step, dict):
            continue
        stage = step.get("key") or stage
        stage_label = step.get("label") or stage_label
        try:
            percent = max(percent, int(step.get("percent") or 0))
        except Exception:
            pass
    status = _TASK_STATUS_MAP.get(str(job.get("status") or ""), job.get("status") or "queued")
    if status == "running" and job.get("stop_requested"):
        stage_label = "正在停止"
    return {
        "task_id": job.get("job_id"),
        "platform": job.get("platform") or "",
        "keyword": job.get("search_keyword") or "",
        "target_count": job.get("target_count") or 0,
        "risk_level": job.get("risk_level") or "",
        "content_filter": job.get("content_filter") or "",
        "browser_mode": job.get("browser_mode") or "",
        "status": status,
        "stage": stage,
        "stage_label": stage_label,
        "percent": percent,
        "message": job.get("msg") or "",
        "error": job.get("error") or "",
        "actual_count": job.get("actual_count") or 0,
        "shortfall": job.get("shortfall"),
        "quota_clamped": 1 if job.get("quota_clamped") else 0,
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "updated_at": time.time(),
    }


def persist_task_snapshot(job_id, force=False):
    """把内存任务状态同步到数据库（默认 1 秒节流）。"""
    if not job_id:
        return False
    now = time.time()
    last = _TASK_PERSIST_TS.get(job_id, 0)
    if not force and (now - last) < 1.0:
        return False
    job = _discovery_job_snapshot(job_id)
    if not job:
        return False
    fields = _task_payload_from_job(job)
    if not fields.get("task_id"):
        return False
    _TASK_PERSIST_TS[job_id] = now
    try:
        with get_db() as conn:
            conn.execute(
                "INSERT INTO scrape_tasks (task_id, platform, keyword, target_count, risk_level,"
                " content_filter, browser_mode, status, stage, stage_label, percent, message, error,"
                " actual_count, shortfall, quota_clamped, created_at, started_at, finished_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(task_id) DO UPDATE SET"
                " status=excluded.status, stage=excluded.stage, stage_label=excluded.stage_label,"
                " percent=excluded.percent, message=excluded.message, error=excluded.error,"
                " actual_count=excluded.actual_count, shortfall=excluded.shortfall,"
                " quota_clamped=excluded.quota_clamped, started_at=excluded.started_at,"
                " finished_at=excluded.finished_at, updated_at=excluded.updated_at",
                (
                    fields["task_id"], fields["platform"], fields["keyword"], fields["target_count"],
                    fields["risk_level"], fields["content_filter"], fields["browser_mode"],
                    fields["status"], fields["stage"], fields["stage_label"], fields["percent"],
                    fields["message"], fields["error"], fields["actual_count"], fields["shortfall"],
                    fields["quota_clamped"], job.get("created_at") or now, fields["started_at"],
                    fields["finished_at"], fields["updated_at"],
                ),
            )
    except Exception as exc:
        app_log("warn", "task.persist_failed", job_id=job_id, error=str(exc)[:160])
        return False
    return True


def task_queue_position(job_id):
    """排队位次（1 开始），运行中返回 None。"""
    if not job_id:
        return None
    try:
        with get_db() as conn:
            rows = list(conn.execute(
                "SELECT task_id FROM scrape_tasks WHERE status = 'queued' ORDER BY created_at ASC"))
        for idx, row in enumerate(rows):
            if row["task_id"] == job_id:
                return idx + 1
    except Exception:
        pass
    return None


# ── 浏览器标签页兜底清理 ────────────────────────────────────────────────────
# 只清理「任务期间新出现、且属于被抓平台域名」的标签页，不碰任务开始前就存在的页面。
SCRAPE_TAB_HOSTS = (
    "instagram.com", "tiktok.com", "reddit.com", "x.com", "twitter.com", "producthunt.com",
)


def _chrome_pages():
    """返回 {tab_id: url}；Chrome 调试口不可用时返回 None。"""
    try:
        with urllib.request.urlopen(
                "http://127.0.0.1:%d/json/list" % CHROME_REMOTE_DEBUGGING_PORT, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return {t["id"]: (t.get("url") or "") for t in data if t.get("type") == "page"}
    except Exception:
        return None


def _close_extra_tabs(baseline):
    """关掉任务期间新开的抓取站点标签页，返回关闭数量。"""
    if baseline is None:
        return 0
    current = _chrome_pages()
    if not current:
        return 0
    closed = 0
    for tab_id, url in current.items():
        if tab_id in baseline:
            continue
        host = urllib.parse.urlparse(url).hostname or ""
        if not any(host == h or host.endswith("." + h) for h in SCRAPE_TAB_HOSTS):
            continue
        try:
            urllib.request.urlopen(
                "http://127.0.0.1:%d/json/close/%s" % (CHROME_REMOTE_DEBUGGING_PORT, tab_id),
                timeout=3).read()
            closed += 1
        except Exception:
            pass
    return closed


# ── 僵尸子进程看门狗 ────────────────────────────────────────────────────────
def _zombie_children():
    """扫描 /proc，返回当前进程名下已退出但没被 wait 的子进程 {pid: comm}。"""
    me = os.getpid()
    found = {}
    try:
        names = os.listdir("/proc")
    except Exception:
        return found
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % name, "rb") as fh:
                raw = fh.read().decode("utf-8", "replace")
            rest = raw[raw.rindex(")") + 2:].split()
            if rest[0] == "Z" and int(rest[1]) == me:
                found[int(name)] = raw[raw.index("(") + 1:raw.rindex(")")]
        except Exception:
            continue
    return found


def _reap_zombies(previous_pids):
    """连续两次扫描都在的僵尸才回收（避免和正在 wait 的线程抢），返回 (回收列表, 本次僵尸集合)。"""
    current = _zombie_children()
    reaped = []
    for pid, comm in current.items():
        if pid not in previous_pids:
            continue
        try:
            os.waitpid(pid, os.WNOHANG)
            reaped.append((pid, comm))
        except ChildProcessError:
            pass
        except Exception:
            pass
    return reaped, set(current.keys())


def _zombie_watchdog_loop():
    previous = set()
    while True:
        time.sleep(30)
        try:
            reaped, previous = _reap_zombies(previous)
            for pid, comm in reaped:
                app_log("warn", "zombie.reaped", pid=pid, comm=comm)
        except Exception as exc:
            app_log("warn", "zombie.watchdog_failed", error=str(exc)[:160])


# ── 队列 / worker ───────────────────────────────────────────────────────────
def enqueue_discovery_job(job_id, data, source="ui", client_ref=None,
                          callback_url=None, schedule_id=None):
    """把任务写入任务表并放进全局队列。"""
    if not job_id:
        return False
    job = _discovery_job_snapshot(job_id) or {}
    now = time.time()
    try:
        with get_db() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO scrape_tasks"
                " (task_id, source, client_ref, platform, keyword, target_count, risk_level,"
                "  content_filter, browser_mode, options_json, status, stage, stage_label, percent,"
                "  message, queue_position, quota_clamped, actual_count, shortfall, callback_url,"
                "  callback_state, schedule_id, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    job_id, source or "ui", client_ref, job.get("platform") or "",
                    job.get("search_keyword") or "", job.get("target_count") or 0,
                    (data or {}).get("risk_level") or "", (data or {}).get("content_filter") or "",
                    job.get("browser_mode") or "", json.dumps(data or {}, ensure_ascii=False),
                    "queued", "", "", 0, "排队中", None,
                    1 if job.get("quota_clamped") else 0, 0, None,
                    callback_url or "", "pending" if callback_url else "none",
                    schedule_id or "", now, now,
                ),
            )
            conn.execute(
                "UPDATE scrape_tasks SET queue_position = ("
                " SELECT COUNT(*) FROM scrape_tasks t2"
                " WHERE t2.status = 'queued' AND t2.created_at <= scrape_tasks.created_at"
                ") WHERE task_id = ?", (job_id,))
    except Exception as exc:
        app_log("warn", "task.enqueue_db_failed", job_id=job_id, error=str(exc)[:160])

    try:
        TASK_QUEUE.put_nowait((job_id, copy.deepcopy(data or {})))
    except queue.Full:
        # 队列满：这个任务没被接受，清掉内存和数据库里的占位，由调用方返回 429
        with DISCOVERY_JOBS_LOCK:
            DISCOVERY_JOBS.pop(job_id, None)
        try:
            with get_db() as conn:
                conn.execute("DELETE FROM scrape_tasks WHERE task_id = ?", (job_id,))
        except Exception:
            pass
        return "full"
    ensure_task_worker()
    return True


def ensure_task_worker():
    global _TASK_WORKER_STARTED
    if _TASK_WORKER_STARTED:
        return True
    with _TASK_WORKER_LOCK:
        if _TASK_WORKER_STARTED:
            return True
        _TASK_WORKER_STARTED = True
        _recover_tasks_on_boot()
        threading.Thread(target=_task_worker_loop, name="scrape-task-worker", daemon=True).start()
        threading.Thread(target=_schedule_loop, name="scrape-schedule", daemon=True).start()
        threading.Thread(target=_zombie_watchdog_loop, name="zombie-watchdog", daemon=True).start()
    return True


def _recover_tasks_on_boot():
    """重启恢复：上个进程遗留的运行中标失败，排队中重新入队。

    只处理「当前进程内存里没有」的任务，避免把刚创建的任务再入队一次（重复执行）。
    """
    try:
        with get_db() as conn:
            running = [dict(r) for r in conn.execute(
                "SELECT task_id FROM scrape_tasks WHERE status = 'running'")]
            queued = [dict(r) for r in conn.execute(
                "SELECT task_id, options_json, source, client_ref, callback_url, schedule_id, created_at"
                " FROM scrape_tasks WHERE status = 'queued' ORDER BY created_at ASC")]
        with DISCOVERY_JOBS_LOCK:
            live_ids = set(DISCOVERY_JOBS.keys())
        running = [r for r in running if r["task_id"] not in live_ids]
        queued = [r for r in queued if r["task_id"] not in live_ids]
        for row in running:
            task_update(row["task_id"], status="failed", error="服务重启，任务中断",
                        finished_at=time.time(), stage_label="已中断")
        recovered = 0
        for row in queued:
            try:
                data = json.loads(row.get("options_json") or "{}")
            except Exception:
                data = {}
            if not data.get("platform"):
                task_update(row["task_id"], status="failed", error="重启恢复失败：缺少任务参数",
                            finished_at=time.time(), stage_label="无法恢复")
                continue
            _rebuild_job_for_task(row, data)
            try:
                TASK_QUEUE.put_nowait((row["task_id"], data))
                recovered += 1
            except queue.Full:
                break
        if running or queued:
            app_log("info", "task.recovered", running=len(running), queued=recovered)
    except Exception as exc:
        app_log("warn", "task.recover_failed", error=str(exc)[:160])


def _rebuild_job_for_task(row, data):
    """重启后把排队的任务重新放回内存 job 表。"""
    job_id = row["task_id"]
    with DISCOVERY_JOBS_LOCK:
        if job_id in DISCOVERY_JOBS:
            return
        platform = str((data or {}).get("platform") or "")
        DISCOVERY_JOBS[job_id] = {
            "ok": True,
            "job_id": job_id,
            "status": "queued",
            "platform": platform,
            "platform_name": PLATFORM_NAMES.get(platform, platform),
            "browser_mode": str((data or {}).get("browser_mode") or "headed"),
            "search_keyword": _clean_discovery_search_keyword((data or {}).get("keyword") or ""),
            "target_count": int((data or {}).get("post_limit") or 10),
            "actual_count": 0,
            "posts": [],
            "progress": [],
            "stop_requested": False,
            "msg": "服务重启后重新排队",
            "source": row.get("source") or "ui",
            "created_at": row.get("created_at") or time.time(),
            "updated_at": time.time(),
        }


def _task_worker_loop():
    app_log("info", "task.worker_started")
    while True:
        job_id, data = TASK_QUEUE.get()
        try:
            row = task_get(job_id)
            if row and row.get("status") == "canceled":
                # 排队时被取消：内存 job 也置为结束，避免前端一直转圈
                try:
                    _discovery_job_update(job_id, status="stopped", msg="任务已取消",
                                          finished_at=time.time())
                    persist_task_snapshot(job_id, force=True)
                except Exception:
                    pass
                continue
            task_update(job_id, status="running", started_at=time.time(),
                        queue_position=None, stage="open", stage_label="打开页面",
                        message="任务开始执行")
            with DISCOVERY_JOBS_LOCK:
                job = DISCOVERY_JOBS.get(job_id)
                if job is not None:
                    job["status"] = "running"
                    job["started_at"] = time.time()
            app_log("info", "task.started", task_id=job_id,
                    platform=(data or {}).get("platform"))
            tab_baseline = _chrome_pages()
            try:
                _run_discovery_job(job_id, data)
            finally:
                try:
                    extra_closed = _close_extra_tabs(tab_baseline)
                    if extra_closed:
                        app_log("info", "task.tabs_cleaned", task_id=job_id, closed=extra_closed)
                except Exception:
                    pass
        except Exception as exc:
            app_log("error", "task.worker_error", task_id=job_id, error=str(exc)[:220])
            task_update(job_id, status="failed", error=str(exc)[:400],
                        finished_at=time.time(), stage_label="执行异常")
        finally:
            try:
                _finalize_task(job_id)
            except Exception as exc:
                app_log("warn", "task.finalize_failed", task_id=job_id, error=str(exc)[:160])
            _reindex_queue_positions()
            TASK_QUEUE.task_done()


def _finalize_task(job_id):
    job = _discovery_job_snapshot(job_id) or {}
    persist_task_snapshot(job_id, force=True)
    status = _TASK_STATUS_MAP.get(str(job.get("status") or ""), "failed")
    result_bytes = 0
    payload = None
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT payload_json FROM discovery_history WHERE job_id = ?", (job_id,)).fetchone()
        if row and row["payload_json"]:
            payload = row["payload_json"]
            result_bytes = len(payload.encode("utf-8"))
    except Exception:
        pass
    task_update(
        job_id,
        status=status,
        stage="done" if status == "succeeded" else (job.get("status") or "failed"),
        stage_label="完成" if status == "succeeded" else ("已停止" if status == "canceled" else "失败"),
        percent=100 if status == "succeeded" else (job.get("progress") and job["progress"][-1].get("percent") or 0),
        actual_count=job.get("actual_count") or ((job.get("result") or {}).get("actual_count") or 0),
        shortfall=job.get("shortfall"),
        error=job.get("error") or "",
        message=job.get("msg") or "",
        finished_at=job.get("finished_at") or time.time(),
        result_bytes=result_bytes,
    )
    # 回调带重试（最长约半分钟），放独立线程，别拖住 worker 去跑下一个任务
    threading.Thread(target=_send_callback, args=(job_id, status), daemon=True).start()
    try:
        task_cleanup()
    except Exception:
        pass


def _reindex_queue_positions():
    try:
        with get_db() as conn:
            conn.execute(
                "UPDATE scrape_tasks SET queue_position = ("
                " SELECT COUNT(*) FROM scrape_tasks t2"
                " WHERE t2.status = 'queued' AND t2.created_at <= scrape_tasks.created_at"
                ") WHERE status = 'queued'")
    except Exception:
        pass


def _send_callback(job_id, status):
    """外部回调（本机服务调用时可不填 callback_url）。"""
    try:
        row = task_get(job_id)
        url = (row or {}).get("callback_url") or ""
        if not url or not re.match(r"^https?://", url):
            task_update(job_id, callback_state="none")
            return
        # 调用方就是本机/内网服务，回调地址允许回环和内网（任务接口本身也只对内网开放）
        body = json.dumps({
            "task_id": job_id,
            "status": status,
            "actual_count": (row or {}).get("actual_count"),
            "error": (row or {}).get("error") or "",
            "result_url": "/mideadata/api/tasks/%s/result" % job_id,
        }, ensure_ascii=False).encode("utf-8")
        # 回调目标是本机/内网服务：不能走 .env 里的出网代理，否则代理够不到内网地址
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for delay in (0, 1, 5, 20):
            if delay:
                time.sleep(delay)
            try:
                req = urllib.request.Request(
                    url, data=body,
                    headers={"Content-Type": "application/json"}, method="POST")
                with opener.open(req, timeout=8) as resp:
                    if 200 <= resp.status < 300:
                        task_update(job_id, callback_state="ok")
                        return
            except Exception:
                continue
        task_update(job_id, callback_state="failed")
    except Exception:
        pass


# ── 权限 ────────────────────────────────────────────────────────────────────
def _task_api_allowed():
    """本机/内网服务直调；配置了 MIDEA_API_TOKEN 时也可用 X-API-Key 访问。"""
    tokens = [t.strip() for t in str(os.environ.get("MIDEA_API_TOKEN") or "").split(",") if t.strip()]
    if tokens and request.headers.get("X-API-Key", "") in tokens:
        return True
    try:
        addr = ipaddress.ip_address(str(request.remote_addr or ""))
        if addr.is_loopback or addr.is_private:
            return True
    except Exception:
        pass
    return False


def _task_api_guard():
    if _task_api_allowed():
        return None
    return jsonify({"ok": False, "detail": "无访问权限"}), 403


def apply_task_defaults(data):
    """外部/定时任务补齐和页面「开始抓取」一致的默认参数（复用手动登录态，不先跳登录页）。"""
    data = dict(data or {})
    data.setdefault("extract", True)
    data.setdefault("login_first", False)
    data.setdefault("translate_foreign", False)
    data.setdefault("risk_level", "balanced")
    data.setdefault("content_filter", "all")
    data.setdefault("browser_mode", "headed")
    return data


# ── 任务接口 ────────────────────────────────────────────────────────────────
@app.route("/api/tasks", methods=["GET"])
def task_list_api():
    guard = _task_api_guard()
    if guard:
        return guard
    try:
        limit = int(request.args.get("limit") or 30)
        offset = int(request.args.get("offset") or 0)
    except Exception:
        limit, offset = 30, 0
    items = task_list(
        status=request.args.get("status") or None,
        platform=request.args.get("platform") or None,
        limit=limit,
        offset=offset,
    )
    for item in items:
        try:
            options = json.loads(item.get("options_json") or "{}")
        except Exception:
            options = {}
        item.pop("options_json", None)
        item["params"] = options
        item["queue_position"] = item.get("queue_position") if item.get("status") == "queued" else None
        # 运行中的任务带上内存里的阶段明细，展开时不用再请求一次
        if item.get("status") == "running":
            job = _discovery_job_snapshot(item["task_id"])
            if job:
                item["live"] = {
                    "status": job.get("status"),
                    "msg": job.get("msg"),
                    "progress": (job.get("progress") or [])[-12:],
                }
    return jsonify({"ok": True, "items": items, "limit": limit, "offset": offset})


@app.route("/api/tasks/stats", methods=["GET"])
def task_stats_api():
    guard = _task_api_guard()
    if guard:
        return guard
    stats = task_counts()
    stats.update(task_storage_stats())
    return jsonify({"ok": True, "stats": stats})


@app.route("/api/tasks", methods=["POST"])
def task_create_api():
    guard = _task_api_guard()
    if guard:
        return guard
    data = apply_task_defaults(request.get_json(silent=True) or {})
    payload, status = _create_discovery_job(
        data,
        source=str(data.get("source") or "api"),
        client_ref=str(data.get("client_ref") or "") or None,
        callback_url=str(data.get("callback_url") or "") or None,
    )
    return jsonify(payload), status


@app.route("/api/tasks/<task_id>", methods=["GET"])
def task_detail_api(task_id):
    guard = _task_api_guard()
    if guard:
        return guard
    row = task_get(task_id)
    if not row:
        return jsonify({"ok": False, "detail": "任务不存在"}), 404
    job = _discovery_job_snapshot(task_id)
    if job:
        row["live"] = {
            "status": job.get("status"),
            "msg": job.get("msg"),
            "progress": job.get("progress") or [],
        }
    try:
        row["params"] = json.loads(row.get("options_json") or "{}")
    except Exception:
        row["params"] = {}
    row.pop("options_json", None)
    return jsonify({"ok": True, "task": row})


@app.route("/api/tasks/<task_id>/result", methods=["GET"])
def task_result_api(task_id):
    guard = _task_api_guard()
    if guard:
        return guard
    payload = get_discovery_history(task_id)
    if not payload:
        return jsonify({"ok": False, "detail": "结果不存在或已过期"}), 404
    payload["ok"] = True
    return jsonify(payload)


@app.route("/api/tasks/<task_id>/cancel", methods=["POST"])
def task_cancel_api(task_id):
    guard = _task_api_guard()
    if guard:
        return guard
    row = task_get(task_id)
    if not row:
        return jsonify({"ok": False, "detail": "任务不存在"}), 404
    if row.get("status") in TASK_TERMINAL_STATUSES:
        return jsonify({"ok": False, "detail": "任务已结束", "status": row.get("status")}), 409
    if row.get("status") == "queued":
        task_update(task_id, status="canceled", stage_label="已取消",
                    finished_at=time.time(), error="排队中被取消")
        return jsonify({"ok": True, "status": "canceled"})
    with DISCOVERY_JOBS_LOCK:
        job = DISCOVERY_JOBS.get(task_id)
        if job is not None:
            job["stop_requested"] = True
            job["status"] = "stopping"
            job["msg"] = "正在停止抓取任务"
    try:
        _stop_discovery_active_page(task_id)
    except Exception:
        pass
    task_update(task_id, stage_label="正在停止")
    return jsonify({"ok": True, "status": "canceling"})


@app.route("/api/tasks/<task_id>/retry", methods=["POST"])
def task_retry_api(task_id):
    guard = _task_api_guard()
    if guard:
        return guard
    row = task_get(task_id)
    if not row:
        return jsonify({"ok": False, "detail": "任务不存在"}), 404
    try:
        data = json.loads(row.get("options_json") or "{}")
    except Exception:
        data = {}
    payload, status = _create_discovery_job(
        data,
        source="retry",
        client_ref=(row.get("client_ref") or "") or None,
    )
    return jsonify(payload), status


# ── 定时任务 ────────────────────────────────────────────────────────────────
def _next_run_timestamp(run_at, interval_minutes=None):
    now = time.time()
    if not interval_minutes and run_at and str(run_at).startswith("@interval:"):
        try:
            interval_minutes = int(str(run_at).split(":", 1)[1])
        except Exception:
            interval_minutes = None
    if interval_minutes:
        return now + max(1, int(interval_minutes)) * 60
    if run_at:
        try:
            hour, minute = [int(x) for x in str(run_at).split(":")[:2]]
            today = datetime.datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0)
            ts = time.mktime(today.timetuple())
            return ts if ts > now else ts + 86400
        except Exception:
            return now + 86400
    return now + 86400


@app.route("/api/task-schedules", methods=["GET"])
def schedule_list_api():
    guard = _task_api_guard()
    if guard:
        return guard
    return jsonify({"ok": True, "items": schedule_list()})


@app.route("/api/task-schedules", methods=["POST"])
def schedule_create_api():
    guard = _task_api_guard()
    if guard:
        return guard
    data = request.get_json(silent=True) or {}
    platform = str(data.get("platform") or "").strip()
    if platform not in PLATFORM_DISCOVERY_URLS:
        return jsonify({"ok": False, "detail": "不支持的平台"}), 400
    schedule_id = hashlib.md5(("%s-%s-%s" % (time.time(), random.random(), platform)).encode("utf-8")).hexdigest()[:12]
    now = time.time()
    fields = {
        "schedule_id": schedule_id,
        "name": str(data.get("name") or "")[:80],
        "platform": platform,
        "keyword": _clean_discovery_search_keyword(data.get("keyword") or ""),
        "target_count": max(1, min(50, int(data.get("post_limit") or 10))),
        "risk_level": str(data.get("risk_level") or "balanced"),
        "content_filter": str(data.get("content_filter") or "all"),
        "run_at": ("@interval:%d" % max(1, int(data.get("interval_minutes")))
                   if data.get("interval_minutes") else str(data.get("run_at") or "")),
        "enabled": 1 if data.get("enabled", True) else 0,
        "last_run_at": None,
        "next_run_at": _next_run_timestamp(data.get("run_at"), data.get("interval_minutes")),
        "created_at": now,
    }
    schedule_save(fields)
    return jsonify({"ok": True, "schedule": fields}), 201


@app.route("/api/task-schedules/<schedule_id>", methods=["PATCH", "DELETE"])
def schedule_modify_api(schedule_id):
    guard = _task_api_guard()
    if guard:
        return guard
    row = schedule_get(schedule_id)
    if not row:
        return jsonify({"ok": False, "detail": "定时任务不存在"}), 404
    if request.method == "DELETE":
        schedule_delete(schedule_id)
        return jsonify({"ok": True})
    data = request.get_json(silent=True) or {}
    updates = {}
    if "enabled" in data:
        updates["enabled"] = 1 if data.get("enabled") else 0
    for key in ("name", "keyword", "risk_level", "content_filter", "run_at"):
        if key in data:
            updates[key] = str(data.get(key) or "")
    if "post_limit" in data:
        updates["target_count"] = max(1, min(50, int(data.get("post_limit") or 10)))
    if updates:
        schedule_update(schedule_id, **updates)
    return jsonify({"ok": True, "schedule": schedule_get(schedule_id)})


def _schedule_loop():
    while True:
        try:
            now = time.time()
            for row in schedule_list():
                if not row.get("enabled"):
                    continue
                if (row.get("next_run_at") or 0) > now:
                    continue
                data = apply_task_defaults({
                    "platform": row.get("platform"),
                    "keyword": row.get("keyword") or "",
                    "post_limit": row.get("target_count") or 10,
                    "risk_level": row.get("risk_level") or "balanced",
                    "content_filter": row.get("content_filter") or "all",
                    "browser_mode": "headed",
                })
                payload, status = _create_discovery_job(
                    data, source="schedule", schedule_id=row.get("schedule_id"))
                if status == 200:
                    schedule_update(
                        row["schedule_id"],
                        last_run_at=now,
                        next_run_at=_next_run_timestamp(row.get("run_at")),
                    )
                    app_log("info", "task.schedule_enqueued",
                            schedule_id=row.get("schedule_id"), task_id=payload.get("task_id"))
                else:
                    # 配额等原因没建成，顺延 30 分钟再试
                    schedule_update(row["schedule_id"], next_run_at=now + 1800)
        except Exception as exc:
            app_log("warn", "task.schedule_loop_failed", error=str(exc)[:160])
        time.sleep(30)


def _boot_task_service():
    try:
        ensure_task_worker()
    except Exception as exc:
        app_log("warn", "task.worker_boot_failed", error=str(exc)[:160])


_boot_timer = threading.Timer(3.0, _boot_task_service)
_boot_timer.daemon = True
_boot_timer.start()
