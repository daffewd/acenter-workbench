# -*- coding: utf-8 -*-
"""媒体抓取中心的本地扩展路由。

standalone 的原文件一律不改（便于以后拿上游包对照），凡是「嵌进工作台才需要」的
接口都加在这个文件里。加载顺序在所有原模块之后。
"""


@app.route("/api/settings/llm", methods=["GET"])
def fetch_center_llm_target():
    """当前实际使用的模型渠道/模型（给「模型管理」页显示）。

    真实配置在工作台「设置 → 模型配置 → 应用模型分配 → 媒体抓取」，
    这里只做只读回显，避免两处配置打架。
    """
    try:
        import llm_adapter

        info = llm_adapter.describe()
    except Exception as exc:  # noqa: BLE001
        info = {"ok": False, "source": "none", "provider": "", "model": "",
                "fallback": [], "message": "%s: %s" % (type(exc).__name__, exc)}
    return jsonify({"ok": True, "llm": info})


# ── 自动吸收（抓取结果按主题进收藏库，作为日报素材）──────────────────────────


def _latest_done_job():
    """最近一次成功抓取（从 discovery_history 读，进程重启后也能补跑）。"""
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT job_id, platform, status, payload_json FROM discovery_history"
                " WHERE status = 'done' ORDER BY created_at DESC LIMIT 1").fetchone()
    except Exception:  # noqa: BLE001
        return {}
    if not row:
        return {}
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except Exception:  # noqa: BLE001
        payload = {}
    return {"job_id": row["job_id"], "platform": row["platform"],
            "status": row["status"], "result": payload}


@app.route("/api/absorb/config", methods=["GET"])
def absorb_config_get():
    cfg = absorb_settings()
    try:
        import llm_adapter

        cfg["llm"] = llm_adapter.describe()
    except Exception as exc:  # noqa: BLE001
        cfg["llm"] = {"ok": False, "message": str(exc)[:120]}
    cfg["ok"] = True
    return jsonify(cfg)


@app.route("/api/absorb/config", methods=["POST"])
def absorb_config_save():
    data = request.get_json(silent=True) or {}
    cfg = save_absorb_config(data)
    return jsonify({"ok": True, "config": cfg})


@app.route("/api/absorb/run", methods=["POST"])
def absorb_run_now():
    """手动吸收：不传 job_id 就对最近一次成功的抓取跑一遍（补跑历史用）。"""
    data = request.get_json(silent=True) or {}
    job_id = str(data.get("job_id") or "").strip()
    restored = False
    if job_id:
        job = _discovery_job_snapshot(job_id) or {}
    else:
        job = _latest_done_job()
        job_id = str(job.get("job_id") or "")
        restored = True
    if not job:
        return jsonify({"ok": False, "detail": "没有可吸收的抓取任务"}), 404
    posts = (job.get("result") or {}).get("posts") or []
    if not posts:
        return jsonify({"ok": False, "detail": "这个任务没有抓到帖子"}), 400
    result = absorb_posts(posts, platform=job.get("platform") or "", job_id=job_id,
                          topic=data.get("topic") or None,
                          min_score=data.get("min_score"),
                          max_save=data.get("max_save"))
    result["job_id"] = job_id
    result["from_history"] = restored
    return jsonify(result)


@app.route("/api/absorb/daily", methods=["GET"])
def absorb_daily():
    """日报取数：默认今天 0 点到现在，可按 since/until（unix 秒）指定区间。"""
    since = request.args.get("since")
    until = request.args.get("until")
    platform = str(request.args.get("platform") or "").strip()
    if not since:
        now = time.time()
        since = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    try:
        since_v = float(since)
    except Exception:  # noqa: BLE001
        return jsonify({"ok": False, "detail": "since 不是合法时间戳"}), 400
    until_v = None
    if until:
        try:
            until_v = float(until)
        except Exception:  # noqa: BLE001
            until_v = None
    items, total = list_absorbed(since_v, until_v, limit=int(request.args.get("limit") or 200),
                                 platform=platform)
    by_platform = {}
    for item in items:
        key = item.get("platform") or "unknown"
        by_platform[key] = by_platform.get(key, 0) + 1
    return jsonify({
        "ok": True,
        "since": since_v,
        "until": until_v,
        "date_text": time.strftime("%Y-%m-%d %H:%M", time.localtime(since_v)),
        "count": len(items),
        "total": total,
        "by_platform": by_platform,
        "items": items,
    })
