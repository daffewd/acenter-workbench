# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.

REDDIT_GROWTH_DEFAULT_TARGETS = [
    {"name": "r/SaaS", "state": "未验证"},
    {"name": "r/SideProject", "state": "未验证"},
    {"name": "r/productivity", "state": "未验证"},
]

REDDIT_GROWTH_MODES = {
    "safe": {"comment": 3, "post": 1, "like": 5, "min": 10, "max": 25},
    "balanced": {"comment": 5, "post": 1, "like": 10, "min": 6, "max": 18},
    "active": {"comment": 8, "post": 2, "like": 15, "min": 4, "max": 14},
}

REDDIT_GROWTH_STATUS_LABELS = {
    "queued": "排队中",
    "running": "执行中",
    "draft": "草稿",
    "pending_confirm": "待确认",
    "confirmed": "已确认",
    "skipped": "已跳过",
    "done": "已完成",
    "failed": "失败",
}

REDDIT_GROWTH_STATUS_TONES = {
    "running": "green",
    "pending_confirm": "orange",
    "confirmed": "green",
    "done": "green",
    "failed": "red",
    "skipped": "",
    "draft": "",
    "queued": "",
}


def _reddit_growth_now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _reddit_growth_today_prefix():
    return datetime.datetime.now().strftime("%Y-%m-%d")


def _reddit_growth_json_loads(value, fallback):
    if value is None or value == "":
        return copy.deepcopy(fallback)
    try:
        parsed = json.loads(value)
        return parsed if parsed is not None else copy.deepcopy(fallback)
    except Exception:
        return copy.deepcopy(fallback)


def _reddit_growth_clean_username(value):
    text = str(value or "").strip()
    text = re.sub(r"^https?://(www\.)?reddit\.com/user/", "", text, flags=re.I)
    text = text.strip("/ ")
    if text.lower().startswith("u/"):
        text = text[2:]
    return text.strip()


def _reddit_growth_account_dict(row):
    if not row:
        return None
    data = dict(row)
    data["platform_name"] = PLATFORM_NAMES.get(data.get("platform"), data.get("platform"))
    data["group"] = PLATFORM_GROUPS.get(data.get("platform"), "overseas")
    data["group_label"] = PLATFORM_GROUP_LABELS.get(data["group"], "海外平台")
    return data


def _reddit_growth_find_account(conn, account_id=None):
    if account_id:
        row = conn.execute(
            "SELECT * FROM accounts WHERE id=? AND platform='reddit'",
            (account_id,),
        ).fetchone()
        return row
    return conn.execute(
        "SELECT * FROM accounts WHERE platform='reddit' ORDER BY created_at DESC, id DESC LIMIT 1"
    ).fetchone()


def _reddit_growth_default_plan(account_id):
    return {
        "account_id": account_id,
        "mode": "balanced",
        "model": "GLM-4-Flash",
        "topic": "AI 工具 / 效率",
        "commentStyle": "真实经验 + 轻提问",
        "targetCommunities": copy.deepcopy(REDDIT_GROWTH_DEFAULT_TARGETS),
        "dailyPostLimit": 1,
        "dailyCommentLimit": 5,
        "dailyLikeLimit": 10,
        "minIntervalMinutes": 6,
        "maxIntervalMinutes": 18,
    }


def _reddit_growth_row_to_plan(row, account_id):
    plan = _reddit_growth_default_plan(account_id)
    if not row:
        return plan
    targets = _reddit_growth_json_loads(row["target_communities_json"], REDDIT_GROWTH_DEFAULT_TARGETS)
    plan.update({
        "mode": row["mode"] or plan["mode"],
        "model": row["model"] or plan["model"],
        "topic": row["topic"] or plan["topic"],
        "commentStyle": row["comment_style"] or plan["commentStyle"],
        "targetCommunities": targets if isinstance(targets, list) else copy.deepcopy(REDDIT_GROWTH_DEFAULT_TARGETS),
        "dailyPostLimit": int(row["daily_post_limit"] or plan["dailyPostLimit"]),
        "dailyCommentLimit": int(row["daily_comment_limit"] or plan["dailyCommentLimit"]),
        "dailyLikeLimit": int(row["daily_like_limit"] or plan["dailyLikeLimit"]),
        "minIntervalMinutes": int(row["min_interval_minutes"] or plan["minIntervalMinutes"]),
        "maxIntervalMinutes": int(row["max_interval_minutes"] or plan["maxIntervalMinutes"]),
    })
    return plan


def _reddit_growth_normalize_targets(value):
    result = []
    raw_items = value if isinstance(value, list) else []
    for item in raw_items:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            state = str(item.get("state") or "未验证").strip()
        else:
            name = str(item or "").strip()
            state = "未验证"
        if not name:
            continue
        if not name.lower().startswith("r/"):
            name = "r/" + name.strip("/")
        result.append({"name": name[:80], "state": state[:40] or "未验证"})
    return result[:8] or copy.deepcopy(REDDIT_GROWTH_DEFAULT_TARGETS)


def _reddit_growth_upsert_plan(conn, account_id, data):
    existing = conn.execute(
        "SELECT * FROM reddit_growth_plans WHERE account_id=?",
        (account_id,),
    ).fetchone()
    mode = str(data.get("mode") or (existing["mode"] if existing else "balanced")).strip()
    if mode not in REDDIT_GROWTH_MODES:
        mode = "balanced"
    limits = REDDIT_GROWTH_MODES[mode]
    model = str(data.get("model") or (existing["model"] if existing else "GLM-4-Flash")).strip()[:80]
    topic = str(data.get("topic") or (existing["topic"] if existing else "AI 工具 / 效率")).strip()[:160]
    comment_style = str(data.get("commentStyle") or data.get("comment_style") or (existing["comment_style"] if existing else "真实经验 + 轻提问")).strip()[:160]
    targets = _reddit_growth_normalize_targets(
        data.get("targetCommunities") or data.get("target_communities") or (
            _reddit_growth_json_loads(existing["target_communities_json"], REDDIT_GROWTH_DEFAULT_TARGETS) if existing else REDDIT_GROWTH_DEFAULT_TARGETS
        )
    )
    daily_post = int(data.get("dailyPostLimit") or data.get("daily_post_limit") or (existing["daily_post_limit"] if existing else limits["post"]) or limits["post"])
    daily_comment = int(data.get("dailyCommentLimit") or data.get("daily_comment_limit") or (existing["daily_comment_limit"] if existing else limits["comment"]) or limits["comment"])
    daily_like = int(data.get("dailyLikeLimit") or data.get("daily_like_limit") or (existing["daily_like_limit"] if existing else limits["like"]) or limits["like"])
    min_interval = int(data.get("minIntervalMinutes") or data.get("min_interval_minutes") or (existing["min_interval_minutes"] if existing else limits["min"]) or limits["min"])
    max_interval = int(data.get("maxIntervalMinutes") or data.get("max_interval_minutes") or (existing["max_interval_minutes"] if existing else limits["max"]) or limits["max"])
    if max_interval < min_interval:
        min_interval, max_interval = max_interval, min_interval
    now = _reddit_growth_now()
    if existing:
        conn.execute(
            """
            UPDATE reddit_growth_plans
               SET mode=?, model=?, topic=?, comment_style=?, target_communities_json=?,
                   daily_post_limit=?, daily_comment_limit=?, daily_like_limit=?,
                   min_interval_minutes=?, max_interval_minutes=?, updated_at=?
             WHERE account_id=?
            """,
            (
                mode, model, topic, comment_style, json.dumps(targets, ensure_ascii=False),
                daily_post, daily_comment, daily_like, min_interval, max_interval, now, account_id,
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO reddit_growth_plans
                (account_id, mode, model, topic, comment_style, target_communities_json,
                 daily_post_limit, daily_comment_limit, daily_like_limit,
                 min_interval_minutes, max_interval_minutes, updated_at, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                account_id, mode, model, topic, comment_style, json.dumps(targets, ensure_ascii=False),
                daily_post, daily_comment, daily_like, min_interval, max_interval, now, now,
            ),
        )
    return _reddit_growth_row_to_plan(conn.execute(
        "SELECT * FROM reddit_growth_plans WHERE account_id=?",
        (account_id,),
    ).fetchone(), account_id)


def _reddit_growth_fetch_public_profile(username):
    clean = _reddit_growth_clean_username(username)
    if not clean or clean in ("未绑定账号", "unknown"):
        return None, "未配置 Reddit 用户名"
    url = "https://www.reddit.com/user/%s/about.json" % urllib.parse.quote(clean)
    req = urllib.request.Request(url, headers={
        "User-Agent": "media-app-reddit-growth/1.0",
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            payload = json.loads(resp.read().decode("utf-8", "ignore"))
    except Exception as exc:
        return None, str(exc)
    data = payload.get("data") or {}
    if not data:
        return None, "Reddit 未返回 profile data"
    created = data.get("created_utc") or data.get("created")
    age_days = None
    if created:
        try:
            age_days = max(0, int((time.time() - float(created)) / 86400))
        except Exception:
            age_days = None
    return {
        "username": data.get("name") or clean,
        "karma": int(data.get("total_karma") or data.get("link_karma", 0) + data.get("comment_karma", 0) or 0),
        "post_karma": int(data.get("link_karma") or 0),
        "comment_karma": int(data.get("comment_karma") or 0),
        "account_age_days": age_days,
        "raw_json": data,
    }, None


def _reddit_growth_activity_score(profile_row, today_done, removed_count):
    karma = int((profile_row or {}).get("karma") or 0)
    comment_karma = int((profile_row or {}).get("comment_karma") or 0)
    age = int((profile_row or {}).get("account_age_days") or 0)
    score = 0
    score += min(35, karma // 20)
    score += min(20, comment_karma // 10)
    score += min(20, age // 7)
    score += min(20, today_done * 4)
    score -= min(25, removed_count * 8)
    return max(0, min(100, score))


def _reddit_growth_sync_profile(conn, account):
    account_id = account["id"] if account else None
    row = conn.execute(
        "SELECT * FROM reddit_growth_profiles WHERE account_id=?",
        (account_id,),
    ).fetchone() if account_id else None
    today = _reddit_growth_today_prefix()
    today_done = conn.execute(
        """
        SELECT COUNT(*) AS cnt FROM reddit_growth_actions
         WHERE account_id=? AND status IN ('confirmed','done')
           AND created_at>=?
        """,
        (account_id, today),
    ).fetchone()["cnt"] if account_id else 0
    removed_count = conn.execute(
        """
        SELECT COUNT(*) AS cnt FROM reddit_growth_tasks
         WHERE account_id=? AND status='failed'
        """,
        (account_id,),
    ).fetchone()["cnt"] if account_id else 0
    profile, error = _reddit_growth_fetch_public_profile(account.get("username") if account else "")
    now = _reddit_growth_now()
    if profile and account_id:
        base = {
            "karma": profile.get("karma"),
            "comment_karma": profile.get("comment_karma"),
            "account_age_days": profile.get("account_age_days"),
        }
        activity_score = _reddit_growth_activity_score(base, today_done, removed_count)
        risk_level = "low" if activity_score >= 60 else ("medium" if activity_score >= 30 else "high")
        payload = (
            account_id, profile.get("username"), profile.get("karma"), profile.get("post_karma"),
            profile.get("comment_karma"), profile.get("account_age_days"), activity_score,
            risk_level, removed_count, json.dumps(profile.get("raw_json") or {}, ensure_ascii=False),
            None, now, now,
        )
        conn.execute(
            """
            INSERT INTO reddit_growth_profiles
                (account_id, username, karma, post_karma, comment_karma, account_age_days,
                 activity_score, risk_level, removed_count, raw_json, sync_error, updated_at, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(account_id) DO UPDATE SET
                username=excluded.username,
                karma=excluded.karma,
                post_karma=excluded.post_karma,
                comment_karma=excluded.comment_karma,
                account_age_days=excluded.account_age_days,
                activity_score=excluded.activity_score,
                risk_level=excluded.risk_level,
                removed_count=excluded.removed_count,
                raw_json=excluded.raw_json,
                sync_error=NULL,
                updated_at=excluded.updated_at
            """,
            payload,
        )
        row = conn.execute("SELECT * FROM reddit_growth_profiles WHERE account_id=?", (account_id,)).fetchone()
    elif account_id:
        if row:
            activity_score = _reddit_growth_activity_score(dict(row), today_done, removed_count)
            conn.execute(
                "UPDATE reddit_growth_profiles SET activity_score=?, removed_count=?, sync_error=?, updated_at=? WHERE account_id=?",
                (activity_score, removed_count, error, now, account_id),
            )
        else:
            conn.execute(
                """
                INSERT INTO reddit_growth_profiles
                    (account_id, username, activity_score, risk_level, removed_count, sync_error, updated_at, created_at)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (account_id, _reddit_growth_clean_username(account.get("username")), 0, "unknown", removed_count, error, now, now),
            )
        row = conn.execute("SELECT * FROM reddit_growth_profiles WHERE account_id=?", (account_id,)).fetchone()
    return row, error


def _reddit_growth_profile_payload(profile_row, account_id, plan, conn):
    today = _reddit_growth_today_prefix()
    today_actions = conn.execute(
        """
        SELECT COUNT(*) AS cnt FROM reddit_growth_actions
         WHERE account_id=? AND status IN ('confirmed','done')
           AND created_at>=?
        """,
        (account_id, today),
    ).fetchone()["cnt"] if account_id else 0
    target_total = int(plan.get("dailyCommentLimit") or 0) + int(plan.get("dailyPostLimit") or 0) + int(plan.get("dailyLikeLimit") or 0)
    if not profile_row:
        return {
            "karma": "未知",
            "postKarma": "未知",
            "commentKarma": "未知",
            "accountAgeDays": "未知",
            "activityScore": 0,
            "riskLevel": "unknown",
            "todayActions": "%s/%s" % (today_actions, target_total),
            "removed": 0,
            "syncError": "未绑定 Reddit 账号" if not account_id else "未同步",
            "updatedAt": "",
        }
    return {
        "karma": profile_row["karma"] if profile_row["karma"] is not None else "未知",
        "postKarma": profile_row["post_karma"] if profile_row["post_karma"] is not None else "未知",
        "commentKarma": profile_row["comment_karma"] if profile_row["comment_karma"] is not None else "未知",
        "accountAgeDays": profile_row["account_age_days"] if profile_row["account_age_days"] is not None else "未知",
        "activityScore": int(profile_row["activity_score"] or 0),
        "riskLevel": profile_row["risk_level"] or "unknown",
        "todayActions": "%s/%s" % (today_actions, target_total),
        "removed": int(profile_row["removed_count"] or 0),
        "syncError": profile_row["sync_error"] or "",
        "updatedAt": profile_row["updated_at"] or "",
    }


def _reddit_growth_task_payload(row):
    data = dict(row)
    status = data.get("status") or "queued"
    detail = _reddit_growth_json_loads(data.get("result_json"), {})
    title = data.get("target_title") or data.get("draft_text") or detail.get("title") or ""
    desc = detail.get("desc") or detail.get("summary") or data.get("error_msg") or ""
    if not desc and data.get("draft_text"):
        desc = "草稿已保存，等待人工确认后在 Reddit 页面执行"
    return {
        "id": data.get("id"),
        "type": data.get("type"),
        "community": data.get("community") or "r/all",
        "targetUrl": data.get("target_url") or "",
        "targetTitle": data.get("target_title") or "",
        "draftText": data.get("draft_text") or "",
        "title": (title or "")[:160],
        "desc": (desc or "")[:220],
        "status": REDDIT_GROWTH_STATUS_LABELS.get(status, status),
        "statusKey": status,
        "statusTone": data.get("status_tone") or REDDIT_GROWTH_STATUS_TONES.get(status, ""),
        "createdAt": data.get("created_at") or "",
        "updatedAt": data.get("updated_at") or "",
    }


def _reddit_growth_today_tasks(conn, account_id, plan):
    today = _reddit_growth_today_prefix()
    rows = conn.execute(
        """
        SELECT type,
               SUM(CASE WHEN status IN ('done','confirmed','running') THEN 1 ELSE 0 END) AS done_count,
               COUNT(*) AS total_count
          FROM reddit_growth_tasks
         WHERE account_id=? AND created_at>=?
         GROUP BY type
        """,
        (account_id, today),
    ).fetchall() if account_id else []
    counts = {r["type"]: dict(r) for r in rows}
    targets = {
        "browse": 1,
        "comment": int(plan.get("dailyCommentLimit") or 5),
        "post": int(plan.get("dailyPostLimit") or 1),
        "like": int(plan.get("dailyLikeLimit") or 10),
    }
    labels = {"browse": "浏览", "comment": "评论草稿", "post": "发帖草稿", "like": "点赞建议"}
    result = []
    for key in ["browse", "comment", "post", "like"]:
        done = int(counts.get(key, {}).get("done_count") or 0)
        total = max(1, targets[key])
        result.append({
            "label": labels[key],
            "percent": min(100, int(done * 100 / total)),
            "value": "%s/%s" % (done, targets[key]),
        })
    return result


def _reddit_growth_trend(conn, account_id):
    now = datetime.datetime.now()
    result = []
    labels = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    max_count = 1
    raw = []
    for idx in range(6, -1, -1):
        day = now - datetime.timedelta(days=idx)
        prefix = day.strftime("%Y-%m-%d")
        count = conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM reddit_growth_actions
             WHERE account_id=? AND created_at>=? AND created_at<?
            """,
            (account_id, prefix, (day + datetime.timedelta(days=1)).strftime("%Y-%m-%d")),
        ).fetchone()["cnt"] if account_id else 0
        raw.append((day, count))
        max_count = max(max_count, count)
    for day, count in raw:
        label = "今天" if day.strftime("%Y-%m-%d") == now.strftime("%Y-%m-%d") else labels[day.weekday()]
        result.append({"day": label, "height": 28 + int(96 * count / max_count), "value": count})
    return result


def _reddit_growth_risks(plan, profile, queue):
    pending = len([item for item in queue if item.get("statusKey") == "pending_confirm"])
    min_interval = int(plan.get("minIntervalMinutes") or 0)
    max_interval = int(plan.get("maxIntervalMinutes") or 0)
    sync_state = "已同步" if not profile.get("syncError") else ("未同步：" + str(profile.get("syncError"))[:40])
    return [
        {"label": "每日发帖上限", "value": str(plan.get("dailyPostLimit") or 0)},
        {"label": "每日评论上限", "value": str(plan.get("dailyCommentLimit") or 0)},
        {"label": "点赞确认上限", "value": str(plan.get("dailyLikeLimit") or 0)},
        {"label": "动作间隔", "value": "%s-%s 分钟" % (min_interval, max_interval)},
        {"label": "待人工确认", "value": "%s 条" % pending},
        {"label": "公开资料同步", "value": sync_state},
    ]


def _reddit_growth_queue(conn, account_id):
    rows = conn.execute(
        """
        SELECT * FROM reddit_growth_tasks
         WHERE account_id=?
         ORDER BY datetime(updated_at) DESC, id DESC
         LIMIT 30
        """,
        (account_id,),
    ).fetchall() if account_id else []
    return [_reddit_growth_task_payload(row) for row in rows]


def _reddit_growth_create_action(conn, account_id, task_id, action_type, status, detail=None):
    conn.execute(
        """
        INSERT INTO reddit_growth_actions (account_id, task_id, action_type, status, detail_json, created_at)
        VALUES (?,?,?,?,?,?)
        """,
        (account_id, task_id, action_type, status, json.dumps(detail or {}, ensure_ascii=False), _reddit_growth_now()),
    )


def _reddit_growth_state(account_id=None, refresh_profile=True):
    with get_db() as conn:
        account = _reddit_growth_find_account(conn, account_id)
        account_payload = _reddit_growth_account_dict(account)
        real_account_id = account["id"] if account else None
        plan_row = conn.execute(
            "SELECT * FROM reddit_growth_plans WHERE account_id=?",
            (real_account_id,),
        ).fetchone() if real_account_id else None
        if real_account_id and not plan_row:
            plan = _reddit_growth_upsert_plan(conn, real_account_id, {})
            conn.commit()
        else:
            plan = _reddit_growth_row_to_plan(plan_row, real_account_id)
        if not real_account_id:
            profile = _reddit_growth_profile_payload(None, None, plan, conn)
            profile["todayActions"] = "0/0"
            return {
                "bound": False,
                "account": None,
                "profile": profile,
                "plan": {**plan, "targetCommunities": []},
                "targets": [],
                "todayTasks": [],
                "queue": [],
                "draft": {
                    "taskId": None,
                    "target": "等待绑定 Reddit 账号",
                    "targetUrl": "",
                    "community": "",
                    "text": "",
                },
                "trend": [],
                "risks": [
                    {"label": "账号绑定", "value": "未绑定 Reddit 账号"},
                    {"label": "公开资料同步", "value": "未开始"},
                    {"label": "动作队列", "value": "无真实任务"},
                ],
                "pendingCount": 0,
            }
        profile_row = None
        if real_account_id:
            if refresh_profile:
                profile_row, _ = _reddit_growth_sync_profile(conn, account_payload)
                conn.commit()
            else:
                profile_row = conn.execute(
                    "SELECT * FROM reddit_growth_profiles WHERE account_id=?",
                    (real_account_id,),
                ).fetchone()
        queue = _reddit_growth_queue(conn, real_account_id)
        profile = _reddit_growth_profile_payload(profile_row, real_account_id, plan, conn)
        return {
            "bound": bool(real_account_id),
            "account": account_payload,
            "profile": profile,
            "plan": plan,
            "targets": plan.get("targetCommunities") or [],
            "todayTasks": _reddit_growth_today_tasks(conn, real_account_id, plan),
            "queue": queue,
            "draft": _reddit_growth_latest_draft(conn, real_account_id, plan),
            "trend": _reddit_growth_trend(conn, real_account_id),
            "risks": _reddit_growth_risks(plan, profile, queue),
            "pendingCount": len([item for item in queue if item.get("statusKey") == "pending_confirm"]),
        }


def _reddit_growth_latest_draft(conn, account_id, plan):
    row = conn.execute(
        """
        SELECT * FROM reddit_growth_tasks
         WHERE account_id=? AND type='comment' AND draft_text IS NOT NULL AND draft_text!=''
         ORDER BY datetime(updated_at) DESC, id DESC
         LIMIT 1
        """,
        (account_id,),
    ).fetchone() if account_id else None
    if row:
        return {
            "taskId": row["id"],
            "target": row["target_title"] or row["target_url"] or "未指定目标帖",
            "targetUrl": row["target_url"] or "",
            "community": row["community"] or "",
            "text": row["draft_text"] or "",
        }
    targets = plan.get("targetCommunities") or REDDIT_GROWTH_DEFAULT_TARGETS
    return {
        "taskId": None,
        "target": "等待输入目标帖或先浏览社区",
        "targetUrl": "",
        "community": (targets[0] or {}).get("name", "r/SaaS") if targets else "r/SaaS",
        "text": "",
    }


@app.route("/api/reddit-growth", methods=["GET"])
def reddit_growth_get_state():
    account_id = request.args.get("account_id", type=int)
    return jsonify(_reddit_growth_state(account_id=account_id, refresh_profile=True))


@app.route("/api/reddit-growth/plan", methods=["PUT"])
def reddit_growth_save_plan():
    data = request.get_json() or {}
    account_id = data.get("account_id") or data.get("accountId")
    with get_db() as conn:
        account = _reddit_growth_find_account(conn, account_id)
        if not account:
            return jsonify({"detail": "请先在账号管理中绑定 Reddit 账号"}), 400
        plan = _reddit_growth_upsert_plan(conn, account["id"], data)
        conn.commit()
    app_log("info", "reddit_growth.plan_saved", account_id=account["id"], mode=plan.get("mode"))
    return jsonify({"ok": True, "plan": plan})


@app.route("/api/reddit-growth/tasks/start", methods=["POST"])
def reddit_growth_start_tasks():
    data = request.get_json() or {}
    account_id = data.get("account_id") or data.get("accountId")
    with get_db() as conn:
        account = _reddit_growth_find_account(conn, account_id)
        if not account:
            return jsonify({"detail": "请先在账号管理中绑定 Reddit 账号"}), 400
        plan = _reddit_growth_upsert_plan(conn, account["id"], data.get("plan") or data)
        targets = plan.get("targetCommunities") or REDDIT_GROWTH_DEFAULT_TARGETS
        target = targets[0] if targets else {"name": "r/SaaS"}
        community = target.get("name") or "r/SaaS"
        url = "https://www.reddit.com/%s/top/?t=day" % community.strip("/")
        now = _reddit_growth_now()
        cur = conn.execute(
            """
            INSERT INTO reddit_growth_tasks
                (account_id, type, community, target_url, target_title, status, status_tone, result_json, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                account["id"], "browse", community, url, "浏览 %s 今日热门帖" % community,
                "running", "green", json.dumps({"desc": "已打开 Reddit，浏览和互动需人工完成"}, ensure_ascii=False), now, now,
            ),
        )
        task_id = cur.lastrowid
        _reddit_growth_create_action(conn, account["id"], task_id, "browse", "running", {"url": url, "community": community})
        conn.commit()
    try:
        result = open_in_chrome(url)
    except RuntimeError as exc:
        with get_db() as conn:
            conn.execute(
                "UPDATE reddit_growth_tasks SET status='failed', status_tone='red', error_msg=?, updated_at=? WHERE id=?",
                (str(exc), _reddit_growth_now(), task_id),
            )
            _reddit_growth_create_action(conn, account["id"], task_id, "browse", "failed", {"error": str(exc)})
            conn.commit()
        return jsonify({"detail": str(exc)}), 500
    app_log("info", "reddit_growth.start", account_id=account["id"], task_id=task_id, url=url)
    return jsonify({"ok": True, "task_id": task_id, "opened": result, "state": _reddit_growth_state(account_id=account["id"], refresh_profile=False)})


@app.route("/api/reddit-growth/draft/comment", methods=["POST"])
def reddit_growth_generate_comment_draft():
    data = request.get_json() or {}
    account_id = data.get("account_id") or data.get("accountId")
    with get_db() as conn:
        account = _reddit_growth_find_account(conn, account_id)
        if not account:
            return jsonify({"detail": "请先在账号管理中绑定 Reddit 账号"}), 400
        plan = _reddit_growth_upsert_plan(conn, account["id"], data.get("plan") or data)
        conn.commit()
    if str(plan.get("model") or "").lower() == "manual":
        return jsonify({"detail": "当前选择仅人工模式，请手动编辑草稿"}), 400
    target = str(data.get("target") or data.get("targetTitle") or "").strip()[:500]
    target_url = str(data.get("target_url") or data.get("targetUrl") or "").strip()[:1000]
    community = str(data.get("community") or "").strip()[:80] or ((plan.get("targetCommunities") or [{}])[0].get("name") or "r/SaaS")
    prompt = (
        "请为 Reddit 生成一条自然评论草稿，只输出 JSON："
        "{\"comment\":\"...\",\"reason\":\"...\"}。\n"
        "要求：像真人讨论，不营销，不带外链，不诱导点赞，不冒充经历；80-160 个英文单词以内；"
        "如果信息不足，用提问或低调补充。\n"
        "社区：%s\n内容方向：%s\n评论风格：%s\n目标帖子：%s\n目标链接：%s"
        % (community, plan.get("topic"), plan.get("commentStyle"), target or "未提供", target_url or "未提供")
    )
    try:
        raw = call_glm_chat(
            [
                {"role": "system", "content": "You write cautious, human-edited Reddit comment drafts for manual review."},
                {"role": "user", "content": prompt},
            ],
            model=plan.get("model"),
            temperature=0.65,
            max_tokens=500,
            response_format={"type": "json_object"},
        )
        parsed = json.loads(raw)
        comment = str(parsed.get("comment") or parsed.get("text") or raw).strip()
        reason = str(parsed.get("reason") or "GLM 生成，等待人工确认").strip()
    except Exception as exc:
        app_log("error", "reddit_growth.draft_failed", account_id=account["id"], error=str(exc))
        return jsonify({"detail": str(exc)}), 500
    if not comment:
        return jsonify({"detail": "模型未返回评论草稿"}), 500
    now = _reddit_growth_now()
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO reddit_growth_tasks
                (account_id, type, community, target_url, target_title, draft_text,
                 status, status_tone, result_json, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                account["id"], "comment", community, target_url, target or "评论草稿",
                comment, "pending_confirm", "orange",
                json.dumps({"desc": reason, "model": plan.get("model")}, ensure_ascii=False), now, now,
            ),
        )
        task_id = cur.lastrowid
        _reddit_growth_create_action(conn, account["id"], task_id, "comment_draft", "pending_confirm", {"model": plan.get("model")})
        conn.commit()
    app_log("info", "reddit_growth.draft_created", account_id=account["id"], task_id=task_id, model=plan.get("model"))
    return jsonify({
        "ok": True,
        "draft": {"taskId": task_id, "target": target or "评论草稿", "targetUrl": target_url, "community": community, "text": comment},
        "state": _reddit_growth_state(account_id=account["id"], refresh_profile=False),
    })


@app.route("/api/reddit-growth/tasks", methods=["POST"])
def reddit_growth_save_task():
    data = request.get_json() or {}
    account_id = data.get("account_id") or data.get("accountId")
    task_type = str(data.get("type") or "comment").strip()
    if task_type not in ("browse", "comment", "post", "like"):
        return jsonify({"detail": "不支持的任务类型"}), 400
    with get_db() as conn:
        account = _reddit_growth_find_account(conn, account_id)
        if not account:
            return jsonify({"detail": "请先在账号管理中绑定 Reddit 账号"}), 400
        now = _reddit_growth_now()
        status = "pending_confirm" if task_type in ("comment", "post", "like") else "queued"
        cur = conn.execute(
            """
            INSERT INTO reddit_growth_tasks
                (account_id, type, community, target_url, target_title, draft_text,
                 status, status_tone, result_json, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                account["id"], task_type, str(data.get("community") or "r/SaaS")[:80],
                str(data.get("targetUrl") or data.get("target_url") or "")[:1000],
                str(data.get("targetTitle") or data.get("target_title") or "人工保存任务")[:500],
                str(data.get("draftText") or data.get("draft_text") or "")[:5000],
                status, REDDIT_GROWTH_STATUS_TONES.get(status, ""),
                json.dumps({"desc": "从工作台保存，等待人工确认"}, ensure_ascii=False), now, now,
            ),
        )
        task_id = cur.lastrowid
        _reddit_growth_create_action(conn, account["id"], task_id, task_type + "_saved", status, {})
        conn.commit()
    return jsonify({"ok": True, "task_id": task_id, "state": _reddit_growth_state(account_id=account["id"], refresh_profile=False)})


@app.route("/api/reddit-growth/tasks/<int:task_id>/confirm", methods=["POST"])
def reddit_growth_confirm_task(task_id):
    with get_db() as conn:
        task = conn.execute("SELECT * FROM reddit_growth_tasks WHERE id=?", (task_id,)).fetchone()
        if not task:
            return jsonify({"detail": "任务不存在"}), 404
        url = task["target_url"] or PLATFORM_CREATOR_URLS.get("reddit") or "https://www.reddit.com/"
        conn.execute(
            "UPDATE reddit_growth_tasks SET status='confirmed', status_tone='green', updated_at=? WHERE id=?",
            (_reddit_growth_now(), task_id),
        )
        _reddit_growth_create_action(conn, task["account_id"], task_id, task["type"], "confirmed", {"url": url})
        conn.commit()
    try:
        result = open_in_chrome(url)
    except RuntimeError as exc:
        return jsonify({"detail": str(exc)}), 500
    return jsonify({"ok": True, "opened": result, "state": _reddit_growth_state(account_id=task["account_id"], refresh_profile=False)})


@app.route("/api/reddit-growth/tasks/<int:task_id>/skip", methods=["POST"])
def reddit_growth_skip_task(task_id):
    with get_db() as conn:
        task = conn.execute("SELECT * FROM reddit_growth_tasks WHERE id=?", (task_id,)).fetchone()
        if not task:
            return jsonify({"detail": "任务不存在"}), 404
        conn.execute(
            "UPDATE reddit_growth_tasks SET status='skipped', status_tone='', updated_at=? WHERE id=?",
            (_reddit_growth_now(), task_id),
        )
        _reddit_growth_create_action(conn, task["account_id"], task_id, task["type"], "skipped", {})
        conn.commit()
    return jsonify({"ok": True, "state": _reddit_growth_state(account_id=task["account_id"], refresh_profile=False)})
