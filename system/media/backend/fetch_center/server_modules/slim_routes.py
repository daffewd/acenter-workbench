# -*- coding: utf-8 -*-
# Static frontend and minimal account APIs for the migrated app.

import hashlib
import os

from flask import Response


def row_to_dict(row):
    return dict(row) if row else None


def rows_to_list(rows):
    return [dict(r) for r in rows]


# ── 账号管理台 ──────────────────────────────────────────────────────────────
# 状态取值与展示
ACCOUNT_STATUSES = ("active", "observing", "limited", "banned")
ACCOUNT_STATUS_LABELS = {
    "active": "正常",
    "observing": "新号观察期",
    "limited": "限流/待接码",
    "banned": "已封禁",
}
ACCOUNT_STATUS_TONES = {
    "active": "green",
    "observing": "orange",
    "limited": "orange",
    "banned": "red",
}
ACCOUNT_TYPES = ("main", "alt")
ACCOUNT_TYPE_LABELS = {"main": "主号", "alt": "小号"}
ACCOUNT_FIELD_LABELS = {
    "account_type": "类型",
    "username": "账号",
    "nickname": "备注",
    "email": "绑定邮箱",
    "two_factor": "辅助手机/2FA",
    "fingerprint_env": "指纹环境",
    "proxy_ip": "代理 IP",
    "registered_at": "注册时间",
    "status": "状态",
}
# 可改字段（PATCH / 批量 共用）
ACCOUNT_PATCH_FIELDS = (
    "username", "nickname", "email", "two_factor",
    "fingerprint_env", "proxy_ip", "registered_at", "status", "account_type",
)
ACCOUNT_PLATFORM_ABBR = {
    "reddit": "RD", "instagram": "INS", "tiktok": "TT", "x": "X", "product_hunt": "PH",
    "youtube": "YT", "facebook": "FB", "linkedin": "LI", "threads": "TH", "medium": "MD",
    "xiaohongshu": "XHS", "douyin": "DY", "weibo": "WB", "douban": "DB",
}
# 号龄分层：<7 天算新号，7~30 次新，>30 老号；0~3 极高危、4~7 敏感养号、>7 相对安全
ACCOUNT_NEW_DAYS = 7
ACCOUNT_MID_DAYS = 30
ACCOUNT_DANGER_DAYS = 4
# 代理 / 指纹环境的封号率告警阈值
ENV_WARN_MIN_TOTAL = 3
ENV_WARN_RATE = 0.5
# 账号管理台口令（存 app_settings，缺省即初始口令）
ACCOUNT_PASSWORD_KEY = "accounts_password"
DEFAULT_ACCOUNT_PASSWORD = "1234"


def _parse_account_date(value):
    text = str(value or "").strip()
    if not text:
        return None
    matched = re.match(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text)
    if not matched:
        return None
    try:
        return datetime.date(int(matched.group(1)), int(matched.group(2)), int(matched.group(3)))
    except ValueError:
        return None


def _account_age_days(row):
    """号龄 = 今天 − 注册时间；没填注册时间就退回建号时间。"""
    day = _parse_account_date((row or {}).get("registered_at")) or _parse_account_date((row or {}).get("created_at"))
    if not day:
        return None
    return max(0, (datetime.date.today() - day).days)


def _account_age_stage(days):
    if days is None:
        return "unknown"
    if days < ACCOUNT_DANGER_DAYS:
        return "danger"
    if days <= ACCOUNT_NEW_DAYS:
        return "warming"
    return "safe"


def _account_age_bucket(days):
    if days is None:
        return "unknown"
    if days < ACCOUNT_NEW_DAYS:
        return "new"
    if days <= ACCOUNT_MID_DAYS:
        return "mid"
    return "old"


def _account_status_label(status):
    key = str(status or "").strip().lower()
    return ACCOUNT_STATUS_LABELS.get(key, key or "未知")


def _account_need_warmup_today(item):
    """今日需养号：没封、还在危险期/观察期、且今天还没登录过。"""
    if not item or item.get("status") == "banned":
        return False
    if item.get("age_stage") not in ("danger", "warming") and item.get("status") != "observing":
        return False
    return not item.get("login_today")


def _account_event(conn, account_id, kind, text):
    conn.execute(
        "INSERT INTO account_events (account_id, kind, text) VALUES (?, ?, ?)",
        (account_id, kind, text),
    )


def _get_account_password():
    with get_db() as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key=?", (ACCOUNT_PASSWORD_KEY,)).fetchone()
    value = str(row["value"]).strip() if row and row["value"] is not None else ""
    return value or DEFAULT_ACCOUNT_PASSWORD


def _account_payload(row):
    data = row_to_dict(row)
    if not data:
        return None
    platform = data.get("platform")
    data["platform_name"] = PLATFORM_NAMES.get(platform, platform)
    data["icon_url"] = PLATFORM_ICON_URLS.get(platform)
    data["login_url"] = PLATFORM_LOGIN_URLS.get(platform)
    data["creator_url"] = PLATFORM_CREATOR_URLS.get(platform)
    data["group"] = PLATFORM_GROUPS.get(platform, "overseas")
    data["group_label"] = PLATFORM_GROUP_LABELS.get(data["group"], "海外平台")
    # 账号管理台的派生字段
    data["status"] = str(data.get("status") or "active").strip().lower()
    data["status_label"] = _account_status_label(data["status"])
    data["status_tone"] = ACCOUNT_STATUS_TONES.get(data["status"], "gray")
    data["account_type"] = str(data.get("account_type") or "alt").strip().lower()
    if data["account_type"] not in ACCOUNT_TYPES:
        data["account_type"] = "alt"
    data["account_type_label"] = ACCOUNT_TYPE_LABELS.get(data["account_type"], "小号")
    data["code"] = "#%s-%04d" % (
        ACCOUNT_PLATFORM_ABBR.get(platform, str(platform or "?").upper()[:3]),
        int(data.get("id") or 0),
    )
    data["has_cookie"] = bool(str(data.get("cookie_json") or "").strip())
    data["age_days"] = _account_age_days(data)
    data["age_stage"] = _account_age_stage(data["age_days"])
    data["age_bucket"] = _account_age_bucket(data["age_days"])
    data["login_today"] = str(data.get("last_login") or "")[:10] == datetime.date.today().isoformat()
    data["profile_key"] = "acct-%d" % int(data.get("id") or 0)
    # 登录态串不外发给浏览器，前端只需要知道有没有
    data.pop("cookie_json", None)
    return data


def _platform_items():
    return [
        {
            "value": key,
            "label": PLATFORM_NAMES.get(key, key),
            "login_url": PLATFORM_LOGIN_URLS.get(key),
            "creator_url": PLATFORM_CREATOR_URLS.get(key),
            "icon_url": PLATFORM_ICON_URLS.get(key),
            "group": PLATFORM_GROUPS.get(key, "overseas"),
            "group_label": PLATFORM_GROUP_LABELS.get(PLATFORM_GROUPS.get(key, "overseas"), "海外平台"),
        }
        for key in ACCOUNT_PLATFORMS
        if key in PLATFORM_NAMES
    ]


@app.route("/")
def serve_index():
    resp = send_from_directory(FRONTEND_DIR, "index.html")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@app.route("/<path:filename>")
def serve_static(filename):
    resp = send_from_directory(FRONTEND_DIR, filename)
    if filename.endswith(".html"):
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
    return resp


@app.route("/api/logs", methods=["GET"])
def get_logs():
    try:
        since = int(request.args.get("since", 0))
    except Exception:
        since = 0
    with _app_log_lock:
        items = [copy.deepcopy(item) for item in _app_log_buffer if int(item.get("id", 0)) > since]
        latest = _app_log_seq
    return jsonify({"items": items, "latest": latest})


@app.route("/api/accounts/platforms", methods=["GET"])
def list_platforms():
    return jsonify(_platform_items())


@app.route("/api/accounts", methods=["GET"])
def list_accounts():
    platform = str(request.args.get("platform") or "").strip().lower()
    params = []
    where = "WHERE platform IN (%s)" % ",".join("?" for _ in ACCOUNT_PLATFORMS)
    params.extend(ACCOUNT_PLATFORMS)
    if platform:
        if platform not in ACCOUNT_PLATFORMS:
            return jsonify([])
        where += " AND platform=?"
        params.append(platform)
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM accounts %s ORDER BY platform, id DESC" % where,
            tuple(params),
        ).fetchall()
    return jsonify([_account_payload(row) for row in rows])


@app.route("/api/accounts", methods=["POST"])
def save_account():
    data = request.get_json() or {}
    platform = str(data.get("platform") or "").strip().lower()
    username = str(data.get("username") or "").strip()
    nickname = str(data.get("nickname") or "").strip()
    status = str(data.get("status") or "active").strip().lower() or "active"
    if platform not in ACCOUNT_PLATFORMS:
        return jsonify({"detail": "只支持 Reddit/TikTok/Instagram/X/Product Hunt/YouTube/Facebook/LinkedIn/Threads/Medium 账号"}), 400
    if not username:
        return jsonify({"detail": "账号用户名不能为空"}), 400
    if status not in ACCOUNT_STATUSES:
        return jsonify({"detail": "不支持的账号状态: " + status}), 400
    account_type = str(data.get("account_type") or "alt").strip().lower() or "alt"
    if account_type not in ACCOUNT_TYPES:
        return jsonify({"detail": "不支持的账号类型: " + account_type}), 400
    extra = {
        "email": str(data.get("email") or "").strip(),
        "two_factor": str(data.get("two_factor") or "").strip(),
        "fingerprint_env": str(data.get("fingerprint_env") or "").strip(),
        "proxy_ip": str(data.get("proxy_ip") or "").strip(),
        "registered_at": str(data.get("registered_at") or "").strip(),
    }
    with get_db() as conn:
        existing = conn.execute(
            "SELECT * FROM accounts WHERE platform=? AND username=?",
            (platform, username),
        ).fetchone()
        if existing:
            sets = ["nickname=?", "status=?", "account_type=?"]
            params = [nickname, status, account_type]
            for key, value in extra.items():
                if value:          # 表单留空表示「不改」，清空请走 PATCH
                    sets.append("%s=?" % key)
                    params.append(value)
            params.append(existing["id"])
            conn.execute("UPDATE accounts SET %s WHERE id=?" % ", ".join(sets), tuple(params))
            account_id = existing["id"]
            _account_event(conn, account_id, "updated", "通过录入表单更新资料")
        else:
            cur = conn.execute(
                "INSERT INTO accounts (platform, nickname, username, status, account_type,"
                " email, two_factor, fingerprint_env, proxy_ip, registered_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (platform, nickname, username, status, account_type, extra["email"], extra["two_factor"],
                 extra["fingerprint_env"], extra["proxy_ip"], extra["registered_at"]),
            )
            account_id = cur.lastrowid
            _account_event(conn, account_id, "created", "录入账号")
        conn.commit()
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
    app_log("info", "account.saved", platform=platform, username=username)
    return jsonify({"ok": True, "account": _account_payload(row)})


@app.route("/api/accounts/<int:account_id>", methods=["DELETE"])
def delete_account(account_id):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
        if not row:
            return jsonify({"detail": "账号不存在"}), 404
        if row["platform"] not in ACCOUNT_PLATFORMS:
            return jsonify({"detail": "账号不属于当前应用范围"}), 400
        conn.execute("DELETE FROM accounts WHERE id=?", (account_id,))
        conn.commit()
    app_log("info", "account.deleted", account_id=account_id)
    return jsonify({"ok": True})


@app.route("/api/accounts/creator-center", methods=["POST"])
def open_creator_center():
    data = request.get_json() or {}
    platform = str(data.get("platform") or "").strip().lower()
    if platform not in ACCOUNT_PLATFORMS:
        return jsonify({"detail": "不支持的平台: " + platform}), 400
    creator_url = PLATFORM_CREATOR_URLS.get(platform) or PLATFORM_DISCOVERY_URLS.get(platform)
    if not creator_url:
        return jsonify({"detail": "暂未配置该平台入口地址"}), 400
    try:
        result = open_in_chrome(creator_url)
        wait_for_chrome_debug_port(timeout=12)
    except RuntimeError as exc:
        return jsonify({"detail": str(exc)}), 500
    return jsonify({
        "ok": True,
        "platform": platform,
        "platform_name": PLATFORM_NAMES.get(platform, platform),
        "creator_url": creator_url,
        "result": result,
    })


@app.route("/api/accounts/<int:account_id>/login", methods=["POST"])
def login_account(account_id):
    with get_db() as conn:
        account = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
    if not account:
        return jsonify({"detail": "账号不存在"}), 404
    platform = account["platform"]
    if platform not in ACCOUNT_PLATFORMS:
        return jsonify({"detail": "不支持的平台: " + platform}), 400
    login_url = PLATFORM_LOGIN_URLS.get(platform)
    if not login_url:
        return jsonify({"detail": "暂未配置该平台登录地址"}), 400
    profile_key = "acct-%d" % account_id
    if discovery_jobs_running():
        return jsonify({"detail": "抓取任务进行中，先停止抓取再切换账号环境"}), 409
    try:
        result = open_in_chrome(login_url, profile_key=profile_key)
    except RuntimeError as exc:
        return jsonify({"detail": str(exc)}), 500
    msg = "已打开登录页面，请在 Chrome 中完成真人登录"
    if result.get("switched"):
        msg = "已切换到该账号的独立浏览器环境（重启约 4 秒），请在 Chrome 中完成登录"
    return jsonify({
        **result,
        "platform": platform,
        "platform_name": PLATFORM_NAMES.get(platform, platform),
        "account_id": account_id,
        "msg": msg,
    })


def discovery_jobs_running():
    """有抓取任务在排队/运行？切浏览器环境会杀掉它用的那个 Chrome。"""
    try:
        with DISCOVERY_JOBS_LOCK:
            return any(
                str(job.get("status") or "") in ("queued", "running")
                for job in DISCOVERY_JOBS.values()
            )
    except Exception:
        return False


@app.route("/api/chrome/profile", methods=["GET"])
def chrome_profile_status():
    """当前 noVNC 桌面上跑的是哪个浏览器环境。"""
    profile_dir = current_chrome_profile_dir()
    profile_key = current_chrome_profile_key()
    account_id = None
    if profile_key and profile_key.startswith("acct-"):
        try:
            account_id = int(profile_key.split("-", 1)[1])
        except (TypeError, ValueError):
            account_id = None
    return jsonify({
        "ok": True,
        "running": bool(profile_dir),
        "profile_dir": profile_dir,
        "profile_key": profile_key,
        "account_id": account_id,
    })


@app.route("/api/chrome/profile/activate", methods=["POST"])
def activate_chrome_profile():
    """把 noVNC 桌面切到指定浏览器环境（含切回 default）。"""
    data = request.get_json() or {}
    profile_key = str(data.get("profile_key") or CHROME_DEFAULT_PROFILE_KEY).strip() or CHROME_DEFAULT_PROFILE_KEY
    if discovery_jobs_running():
        return jsonify({"detail": "抓取任务进行中，先停止抓取再切换账号环境"}), 409
    try:
        result = open_in_chrome("about:blank", profile_key=profile_key, force_profile=True)
    except RuntimeError as exc:
        return jsonify({"detail": str(exc)}), 500
    return jsonify({"ok": True, **result, "msg": "已切换到 %s" % result.get("profile_key")})


@app.route("/api/chrome/reset", methods=["POST"])
def reset_chrome_windows():
    """关闭 Chrome 里所有堆积的标签页/窗口（登录页等），只保留一个空白页。"""
    try:
        pages = [p for p in get_chrome_pages() if p.get("type") == "page"]
    except RuntimeError:
        return jsonify({
            "ok": True,
            "closed": 0,
            "msg": "浏览器未运行，无需初始化",
        })
    closed = []
    for page in pages:
        result = close_chrome_page(page, reason="chrome_reset", delay=0)
        closed.append({
            "url": (page.get("url") or "")[:200],
            "ok": bool(result.get("ok")),
        })
    # 重开一个干净的空白页并铺满桌面，避免最后一个窗口被关闭后浏览器进程退出
    reopened = False
    new_page_url = "http://127.0.0.1:%d/json/new?about:blank" % CHROME_REMOTE_DEBUGGING_PORT
    for request_method in ("PUT", "GET"):
        try:
            req = urllib.request.Request(new_page_url, method=request_method)
            raw = urllib.request.urlopen(req, timeout=5).read()
            try:
                normalize_chrome_window(json.loads(raw.decode("utf-8")))
            except Exception:
                pass
            reopened = True
            break
        except Exception:
            continue
    app_log("info", "chrome.reset", closed=len(closed), reopened=reopened)
    return jsonify({
        "ok": True,
        "closed": len(closed),
        "closed_pages": closed,
        "reopened_blank": reopened,
        "msg": "已关闭 %s 个页面，浏览器已初始化" % len(closed) if closed else "浏览器已是干净状态",
    })


@app.route("/api/accounts/login-test", methods=["POST"])
def login_test():
    data = request.get_json() or {}
    platform = str(data.get("platform") or "reddit").strip().lower()
    if platform not in ACCOUNT_PLATFORMS:
        return jsonify({"detail": "不支持的平台: " + platform}), 400
    login_url = PLATFORM_LOGIN_URLS.get(platform)
    if not login_url:
        return jsonify({"detail": "暂未配置该平台登录地址"}), 400
    try:
        result = open_in_chrome(login_url)
    except RuntimeError as exc:
        return jsonify({"detail": str(exc)}), 500
    return jsonify({
        **result,
        "platform": platform,
        "platform_name": PLATFORM_NAMES.get(platform, platform),
        "msg": "已打开登录页面，请在 Chrome 中完成真人登录",
    })


# ── 账号管理台：单账号 / 批量 / 历史 / 看板 / 风控 / 环境 / 口令 ──────────────

def _account_rows(conn):
    where = "WHERE platform IN (%s)" % ",".join("?" for _ in ACCOUNT_PLATFORMS)
    rows = conn.execute(
        "SELECT * FROM accounts %s ORDER BY platform, id DESC" % where,
        tuple(ACCOUNT_PLATFORMS),
    ).fetchall()
    return [_account_payload(row) for row in rows]


def _environment_groups(items, key):
    """按代理 IP / 指纹环境分组，算封号率并给异常告警。"""
    buckets = {}
    for item in items:
        name = str(item.get(key) or "").strip()
        if not name:
            continue
        bucket = buckets.setdefault(name, {"name": name, "total": 0, "banned": 0, "accounts": []})
        bucket["total"] += 1
        if item.get("status") == "banned":
            bucket["banned"] += 1
        bucket["accounts"].append({
            "id": item.get("id"),
            "code": item.get("code"),
            "username": item.get("username"),
            "platform": item.get("platform"),
            "platform_name": item.get("platform_name"),
            "status": item.get("status"),
            "status_label": item.get("status_label"),
            "status_tone": item.get("status_tone"),
            "age_days": item.get("age_days"),
        })
    groups = []
    for bucket in buckets.values():
        bucket["rate"] = round(bucket["banned"] * 100.0 / bucket["total"], 1) if bucket["total"] else 0.0
        bucket["warn"] = bucket["total"] >= ENV_WARN_MIN_TOTAL and bucket["rate"] >= ENV_WARN_RATE * 100
        groups.append(bucket)
    groups.sort(key=lambda g: (-g["rate"], -g["total"], g["name"]))
    return groups


@app.route("/api/accounts/<int:account_id>", methods=["PATCH"])
def update_account(account_id):
    """改单个账号的任意字段，并把每一处改动写进历史。"""
    data = request.get_json() or {}
    with get_db() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
        if not row:
            return jsonify({"detail": "账号不存在"}), 404
        if row["platform"] not in ACCOUNT_PLATFORMS:
            return jsonify({"detail": "账号不属于当前应用范围"}), 400
        sets, params, events = [], [], []
        for field in ACCOUNT_PATCH_FIELDS:
            if field not in data:
                continue
            value = str(data.get(field) or "").strip()
            if field == "status" and value not in ACCOUNT_STATUSES:
                return jsonify({"detail": "不支持的账号状态: " + value}), 400
            if field == "account_type" and value not in ACCOUNT_TYPES:
                return jsonify({"detail": "不支持的账号类型: " + value}), 400
            if field == "username" and not value:
                return jsonify({"detail": "账号用户名不能为空"}), 400
            old = str(row[field] or "")
            if value == old:
                continue
            sets.append("%s=?" % field)
            params.append(value)
            if field == "status":
                text = "状态：%s → %s" % (_account_status_label(old), _account_status_label(value))
            elif field == "account_type":
                text = "类型：%s → %s" % (ACCOUNT_TYPE_LABELS.get(old, old or "（空）"), ACCOUNT_TYPE_LABELS.get(value, value))
            else:
                text = "%s：%s → %s" % (ACCOUNT_FIELD_LABELS.get(field, field), old or "（空）", value or "（空）")
            events.append(text)
        if not sets:
            return jsonify({"ok": True, "account": _account_payload(row), "changed": 0})
        params.append(account_id)
        conn.execute("UPDATE accounts SET %s WHERE id=?" % ", ".join(sets), tuple(params))
        for text in events:
            _account_event(conn, account_id, "update", text)
        conn.commit()
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
    app_log("info", "account.updated", account_id=account_id, changed=len(events))
    return jsonify({"ok": True, "account": _account_payload(row), "changed": len(events)})


@app.route("/api/accounts/batch", methods=["POST"])
def batch_update_accounts():
    """批量改状态 / 备注 / 指纹环境 / 代理 IP。"""
    data = request.get_json() or {}
    ids = []
    for raw in (data.get("ids") or []):
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            continue
    patch = {}
    for field, value in (data.get("patch") or {}).items():
        if field in ACCOUNT_PATCH_FIELDS:
            patch[field] = str(value or "").strip()
    if not ids:
        return jsonify({"detail": "没有选中账号"}), 400
    if not patch:
        return jsonify({"detail": "没有要修改的字段"}), 400
    if "status" in patch and patch["status"] not in ACCOUNT_STATUSES:
        return jsonify({"detail": "不支持的账号状态: " + patch["status"]}), 400
    if "account_type" in patch and patch["account_type"] not in ACCOUNT_TYPES:
        return jsonify({"detail": "不支持的账号类型: " + patch["account_type"]}), 400
    updated = 0
    with get_db() as conn:
        for account_id in ids:
            row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
            if not row or row["platform"] not in ACCOUNT_PLATFORMS:
                continue
            sets, params, events = [], [], []
            for field, value in patch.items():
                old = str(row[field] or "")
                if value == old:
                    continue
                sets.append("%s=?" % field)
                params.append(value)
                if field == "status":
                    text = "批量改状态：%s → %s" % (_account_status_label(old), _account_status_label(value))
                elif field == "account_type":
                    text = "批量改类型：%s → %s" % (ACCOUNT_TYPE_LABELS.get(old, old or "（空）"), ACCOUNT_TYPE_LABELS.get(value, value))
                else:
                    text = "批量改%s：%s → %s" % (ACCOUNT_FIELD_LABELS.get(field, field), old or "（空）", value or "（空）")
                events.append(text)
            if not sets:
                continue
            params.append(account_id)
            conn.execute("UPDATE accounts SET %s WHERE id=?" % ", ".join(sets), tuple(params))
            for text in events:
                _account_event(conn, account_id, "update", text)
            updated += 1
        conn.commit()
    app_log("info", "account.batch_updated", count=updated, fields=list(patch))
    return jsonify({"ok": True, "updated": updated, "fields": list(patch)})


@app.route("/api/accounts/<int:account_id>/events", methods=["GET"])
def list_account_events(account_id):
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM account_events WHERE account_id=? ORDER BY id DESC LIMIT 200",
            (account_id,),
        ).fetchall()
    return jsonify({"items": rows_to_list(rows)})


@app.route("/api/accounts/stats", methods=["GET"])
def account_stats():
    """顶部统计卡：总数 / 存活率 / 观察期 / 今日需养号。"""
    with get_db() as conn:
        items = _account_rows(conn)
    total = len(items)
    banned = sum(1 for it in items if it["status"] == "banned")
    alive = total - banned
    observing = sum(
        1 for it in items
        if it["status"] == "observing"
        or (it["status"] != "banned" and it["age_days"] is not None and it["age_days"] < ACCOUNT_NEW_DAYS)
    )
    need_warmup = [it for it in items if _account_need_warmup_today(it)]
    by_platform = []
    for key in ACCOUNT_PLATFORMS:
        group = [it for it in items if it["platform"] == key]
        by_platform.append({
            "value": key,
            "label": PLATFORM_NAMES.get(key, key),
            "icon_url": PLATFORM_ICON_URLS.get(key),
            "total": len(group),
            "banned": sum(1 for it in group if it["status"] == "banned"),
        })
    return jsonify({
        "ok": True,
        "total": total,
        "alive": alive,
        "banned": banned,
        "survival_rate": round(alive * 100.0 / total, 1) if total else None,
        "observing": observing,
        "need_warmup": len(need_warmup),
        "need_warmup_accounts": need_warmup[:20],
        "by_platform": by_platform,
        "status_counts": {key: sum(1 for it in items if it["status"] == key) for key in ACCOUNT_STATUSES},
    })


@app.route("/api/accounts/alerts", methods=["GET"])
def account_alerts():
    """风控提醒：号龄分层 + 待接码 + 今日需养号 + 代理/环境封号率异常。"""
    with get_db() as conn:
        items = _account_rows(conn)
    danger = [it for it in items if it["age_stage"] == "danger" and it["status"] != "banned"]
    warming = [it for it in items if it["age_stage"] == "warming" and it["status"] != "banned"]
    limited = [it for it in items if it["status"] == "limited"]
    banned = [it for it in items if it["status"] == "banned"]
    need_warmup = [it for it in items if _account_need_warmup_today(it)]
    env_groups = _environment_groups(items, "proxy_ip") + _environment_groups(items, "fingerprint_env")
    env_warn = [g for g in env_groups if g["warn"]]

    alerts = []

    def add(level, kind, title, text, accounts):
        if not accounts:
            return
        alerts.append({
            "level": level,
            "kind": kind,
            "title": title,
            "text": text,
            "count": len(accounts),
            "accounts": accounts[:20],
        })

    add("high", "danger", "极高危期（0~3 天）",
        "这些号注册未满 4 天，禁止任何脚本批量操作，只允许手动登录刷流。", danger)
    add("medium", "warming", "敏感养号期（4~7 天）",
        "已过最高危期但仍在敏感窗口，注意每日点赞/关注上限。", warming)
    add("high", "limited", "限流 / 待接码",
        "这些号当前处于限流或等待验证码状态，需要人工补验证。", limited)
    add("medium", "warmup", "今日需养号",
        "未封禁、仍在危险/观察期，且今天还没登录过 —— 建议今天去登录互动。", need_warmup)
    for group in env_warn:
        add("high", "environment", "环境封号率异常",
            "%s 下 %d 个号已封 %d 个（%.1f%%），建议立即更换该环境下的 IP/指纹。"
            % (group["name"], group["total"], group["banned"], group["rate"]),
            group["accounts"])
    add("low", "banned", "已封禁归档", "已标记封禁的账号，保留用于环境封号率分析。", banned)

    return jsonify({
        "ok": True,
        "alerts": alerts,
        "buckets": {
            "danger": danger,
            "warming": warming,
            "limited": limited,
            "banned": banned,
            "need_warmup": need_warmup,
        },
        "thresholds": {"env_min_total": ENV_WARN_MIN_TOTAL, "env_warn_rate": ENV_WARN_RATE},
    })


@app.route("/api/accounts/environments", methods=["GET"])
def account_environments():
    """代理 IP / 指纹环境 → 账号映射与封号率。"""
    with get_db() as conn:
        items = _account_rows(conn)
    return jsonify({
        "ok": True,
        "proxies": _environment_groups(items, "proxy_ip"),
        "environments": _environment_groups(items, "fingerprint_env"),
        "unassigned": [it for it in items if not str(it.get("proxy_ip") or "").strip()],
        "thresholds": {"env_min_total": ENV_WARN_MIN_TOTAL, "env_warn_rate": ENV_WARN_RATE},
    })


@app.route("/api/accounts/verify-password", methods=["POST"])
def verify_account_password():
    data = request.get_json() or {}
    if str(data.get("password") or "") != _get_account_password():
        return jsonify({"ok": False, "detail": "密码不正确"}), 403
    return jsonify({"ok": True})


@app.route("/api/accounts/change-password", methods=["POST"])
def change_account_password():
    data = request.get_json() or {}
    if str(data.get("old_password") or "") != _get_account_password():
        return jsonify({"detail": "原密码不正确"}), 403
    new_password = str(data.get("new_password") or "").strip()
    if len(new_password) < 4:
        return jsonify({"detail": "新密码至少 4 位"}), 400
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value, updated_at)"
            " VALUES (?, ?, datetime('now','localtime'))",
            (ACCOUNT_PASSWORD_KEY, new_password),
        )
        conn.commit()
    app_log("info", "account.password_changed")
    return jsonify({"ok": True})


# ── 粘贴 Cookie：写入当前浏览器环境并验证登录态 ──────────────────────────────

COOKIE_PLATFORM_DOMAINS = {
    "instagram": ".instagram.com",
    "reddit": ".reddit.com",
    "x": ".x.com",
    "tiktok": ".tiktok.com",
    "product_hunt": ".producthunt.com",
    # 国内平台
    "xiaohongshu": ".xiaohongshu.com",
    "bilibili": ".bilibili.com",
    "toutiao": ".toutiao.com",
    "douyin": ".douyin.com",
    "weibo": ".weibo.com",
    "douban": ".douban.com",
}
COOKIE_MAX_ITEMS = 300
# 🔴 注入 cookie 的默认有效期（天）。必须显式给 expires，否则 CDP 写进去的是
#    session cookie（只活在内存里），Chrome 一关登录态就没了 —— 这是「粘贴了 cookie，
#    下次抓又要登录」的真正原因。Chrome 对 cookie 生命周期的硬上限是 400 天，取 365 稳。
COOKIE_DEFAULT_TTL_DAYS = 365
# 这些 cookie 名属于「登录凭证」，过期时间给足，别让用户三两天又要重贴一次
COOKIE_LONG_LIVED_NAMES = {
    "web_session", "sessionid", "auth_token", "SESSDATA", "token_v2",
    "reddit_session", "_product_hunt_session", "sid_tt", "SUB", "dbcl2",
    "ct0", "sessionid_ss", "sessionid_rs", "csrf_token",
}

# 尽力而为的登录态判定：返回证据，别只看布尔值
COOKIE_USER_SELECTORS = {
    "instagram": 'img[alt*="profile picture" i]',
    "x": '[data-testid="SideNav_AccountSwitcher_Button"]',
    "reddit": '#expand-user-drawer-button, [data-testid="user-drawer-button"]',
    "tiktok": '[data-e2e="profile-icon"]',
    "product_hunt": '[data-testid="user-menu"], header img[alt*="avatar" i]',
}

# 判定必须"有账号证据 + 没有登录表单 + 不是验证码页"，避免"没看到登录链接就算登录"的误报
COOKIE_VERIFY_JS = r"""(() => {
  const selector = %s;
  const href = location.href;
  const body = (document.body.innerText || '').slice(0, 2000);
  const hasPassword = !!document.querySelector('input[type="password"]');
  const hasLoginLink = !!document.querySelector('a[href*="login"], a[href*="signin"], a[href*="sign-in"]');
  const challenge = /recaptcha|challenge|captcha|checkpoint/i.test(href)
    || /verify you are human|confirm you are human|确认您|验证您是真人/i.test(body);
  let user = '';
  if (selector) {
    const el = document.querySelector(selector);
    if (el) {
      user = (el.getAttribute('aria-label') || el.getAttribute('alt') || el.innerText || '')
        .replace(/\s+/g, ' ').trim().slice(0, 40);
      if (/profile picture/i.test(user)) user = user.replace(/['\u2019]s profile picture.*$/i, '').trim();
    }
  }
  return JSON.stringify({
    logged_in: !hasPassword && !challenge && !!user,
    user: user,
    has_password_input: hasPassword,
    has_login_link: hasLoginLink,
    challenge: challenge,
    url: href,
    title: document.title
  });
})()"""


def _parse_cookie_expires(value):
    """把各种写法的过期时间统一成 Unix 秒；判不出来 / 已过期返回 None。

    支持：Unix 秒（1735689600）、Unix 毫秒（1735689600000）、ISO 串、
    HTTP-date（Wed, 08 Nov 2027 15:38:00 GMT）、`-1`/`0`（= session cookie，视为 None）。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        if re.fullmatch(r"-?\d+(\.\d+)?", text):
            num = float(text)
        else:
            return _parse_cookie_date(text)
    if num <= 0:
        return None
    # 毫秒时间戳（13 位）换成秒
    if num > 1e11:
        num = num / 1000.0
    if num < 946684800:  # 2000-01-01 之前的一律当无效
        return None
    return int(num)


def _parse_cookie_date(text):
    """HTTP-date / ISO 时间串 -> Unix 秒（按 UTC 解释，和 cookie 规范一致）。"""
    import calendar

    s = str(text or "").strip()
    s = re.sub(r"^(Mon|Tue|Wed|Thu|Fri|Sat|Sun),\s*", "", s, flags=re.I)
    s = re.sub(r"\s*(GMT|UTC)$", "", s, flags=re.I).strip()
    s = re.sub(r"[Zz]$", "", s).strip()
    for fmt in ("%d %b %Y %H:%M:%S", "%d %B %Y %H:%M:%S", "%d %b %Y",
                "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return int(calendar.timegm(time.strptime(s, fmt)))
        except Exception:  # noqa: BLE001
            continue
    return None



def _cookie_expires_for(cookie, now=None):
    """给一条要注入的 cookie 定过期时间（Unix 秒）。

    优先级：粘贴内容里带的过期时间（未过期才用）→ 默认 TTL。
    返回 (expires_ts, note)，note 是给用户看的异常说明（'expired'/'session'/'default'）。
    """
    now = int(now if now is not None else time.time())
    raw = None
    for key in ("expires", "expirationDate", "expiresAt", "expiry", "expire_time"):
        if key in cookie and cookie.get(key) not in (None, "", -1, "-1", 0, "0"):
            raw = cookie.get(key)
            break
    note = "default"
    if raw is None:
        for key in ("maxAge", "max_age", "max-age"):
            if key in cookie:
                raw = None
                try:
                    age = float(cookie.get(key))
                except Exception:  # noqa: BLE001
                    age = 0
                if age > 0:
                    return now + int(age), "max-age"
                break
    else:
        ts = _parse_cookie_expires(raw)
        if ts is None:
            note = "unparsed"
        elif ts <= now:
            note = "expired"
        else:
            return ts, "given"
    name = str(cookie.get("name") or "")
    days = COOKIE_DEFAULT_TTL_DAYS if name in COOKIE_LONG_LIVED_NAMES else 30
    return now + days * 86400, note


def _parse_cookie_text(text):
    """解析三种粘贴格式：JSON 数组 / JSON 对象 / document.cookie 串。

    🔴 关键：`Set-Cookie` 整行的 `Expires` / `Max-Age` / `Domain` / `Path` 必须留下。
    原实现把它们当噪音跳过，结果注入时只能写 session cookie，浏览器一关就全丢。
    """
    raw = str(text or "").strip()
    if not raw:
        return []
    if raw[0] in "[{":
        try:
            data = json.loads(raw)
        except Exception:
            data = None
        if isinstance(data, list):
            return [c for c in data if isinstance(c, dict) and c.get("name")][:COOKIE_MAX_ITEMS]
        if isinstance(data, dict):
            if data.get("name"):
                return [data]
            return [{"name": str(k), "value": str(v)} for k, v in data.items()][:COOKIE_MAX_ITEMS]
        return []
    # 直接粘贴 Set-Cookie 整行：属性要收，别当成 cookie 名，更不能丢
    #
    # 难点：`;` 既是 cookie 之间的分隔符，也是 cookie 属性的分隔符。
    # `document.cookie` 风格是「a=1; b=2; c=3」（一行多条，无属性）；
    # `Set-Cookie` 风格是「name=v; Path=/; Expires=…」（一行一条 + 属性）。
    # 判据：这一行里出现过属性名 → 整行只产出一条 cookie，其余全是它的属性。
    attr_key_map = {
        "domain": "domain", "path": "path",
        "expires": "expires", "max-age": "maxAge",
        "samesite": "sameSite", "secure": "secure", "httponly": "httpOnly",
    }
    ignore = {"priority", "partitioned", "version", "comment"}
    stripped = raw.replace(";\r\n", ";").replace(";\n", ";")
    parsed = []
    for line in re.split(r"\r?\n", stripped):
        line = line.strip()
        if not line:
            continue
        chunks = [c.strip() for c in line.split(";") if c.strip()]
        head, attrs = [], {}
        for chunk in chunks:
            if "=" in chunk:
                name, value = chunk.split("=", 1)
                name = name.strip()
                value = value.strip().strip('"')
            else:
                name, value = chunk.strip(), ""
            low = name.lower()
            if low in attr_key_map:
                key = attr_key_map[low]
                if key in ("secure", "httpOnly"):
                    attrs[key] = True
                elif key == "sameSite":
                    attrs[key] = value.capitalize() or True
                else:
                    attrs[key] = value
                continue
            if low in ignore:
                continue
            head.append({"name": name, "value": value})
        if not head:
            continue
        if attrs and len(head) == 1:
            # 标准 Set-Cookie 单行：属性属于这一条
            head[0].update(attrs)
            parsed.append(head[0])
        else:
            # 多个 name=value 挤在一行（document.cookie 风格，或粘贴时混了尾巴属性）：
            # 一条都不能丢，属性挂到最后一条上
            if attrs:
                head[-1].update(attrs)
            parsed.extend(head)
    return parsed[:COOKIE_MAX_ITEMS]


def _backup_platform_cookies(websocket_url, home_url, platform):
    """写入前把该平台现有 cookie 落一份到 data/cookie-backup/，覆盖前可回溯。"""
    try:
        response = send_chrome_command(websocket_url, "Network.getCookies", {"urls": [home_url]}, timeout=10)
        existing = (response.get("result") or {}).get("cookies") or []
    except Exception:
        return None
    if not existing:
        return None
    backup_dir = os.path.join(DATA_DIR, "cookie-backup")
    try:
        os.makedirs(backup_dir, exist_ok=True)
        path = os.path.join(backup_dir, "%s-%s.json" % (platform, time.strftime("%Y%m%d-%H%M%S")))
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(existing, handle, ensure_ascii=False)
        return path
    except Exception:
        return None


# ── 嵌入工作台后的改动（拿上游交付包覆盖前请先看这里）─────────────────────────
# 1. `_inject_platform_cookies`：cookie 默认 secure=True；sameSite=None 强制 secure
#    （规范要求，否则 Chrome 静默拒绝，X 的 auth_token / TikTok 的 sessionid 就是这么丢的）；
#    返回 (written, failed) 明细，不再用「写了几条」冒充「登录成功」。
# 2. `inject_discovery_cookie`：不再为注入新开 about:blank 标签（原来那个标签永不关闭，
#    桌面会多一个平台首页标签，紧接着抓取又开一个 = 两个标签）；改为复用现有标签，
#    真需要冷启动才开，验证完立即关掉。另外粘贴内容缺关键登录 cookie 时明确告知。
# 3. `LOGIN_COOKIE_KEYS`：每个平台「没有它就不可能是登录态」的 cookie 名，
#    和后面 `SESSION_COOKIE_NAMES`（只用于查询登录态、故意避开会假阳性的项）用途不同。

# 每个平台的关键登录 cookie：粘贴里缺了它，注入多少条都没用
LOGIN_COOKIE_KEYS = {
    "instagram": ("sessionid",),
    "reddit": ("reddit_session", "token_v2"),
    "x": ("auth_token",),
    "tiktok": ("sessionid",),
    "product_hunt": ("_product_hunt_session",),
    "bilibili": ("SESSDATA",),
    "xiaohongshu": ("web_session",),
    "toutiao": ("sessionid", "sid_tt"),
    "weibo": ("SUB",),
    "douban": ("dbcl2",),
}


def _inject_platform_cookies(websocket_url, cookies, default_domain, home_url=""):
    """把 cookie 逐条写进浏览器（CDP Network.setCookie）。

    返回 (written, failed, notes)，failed 是 [(name, reason)]，notes 是过期时间处理明细。

    🔴 三个必须知道的细节：
    - **必须传 expires**。CDP 的 setCookie 不传 expires 就是 session cookie（只活在内存），
      Chrome 一关就没了 —— 这是「粘贴了 cookie，下次抓又要登录」的根因。日志里
      `written:20, logged_in:true` 看着一切正常，关掉浏览器就全丢。
    - **secure 默认 True**。这些平台全是 https；而 `SameSite=None` 的 cookie 按规范
      必须同时 `Secure`，否则 Chrome 直接拒绝且不报错。用户粘贴的 document.cookie
      串里没有这两个属性，原实现不补 → 关键登录项被静默丢弃。
    - 失败要留原因，不能只数成功条数。
    """
    written = 0
    failed = []
    notes = {}
    now = int(time.time())
    for cookie in cookies:
        params = {
            "name": str(cookie.get("name") or ""),
            "value": str(cookie.get("value") or ""),
            "path": str(cookie.get("path") or "/"),
        }
        if not params["name"]:
            continue
        domain = str(cookie.get("domain") or default_domain or "").strip()
        if domain:
            params["domain"] = domain
        elif home_url:
            # 用户粘贴的是 document.cookie 串（没有 domain），用 url 让 Chrome 自己定域
            params["url"] = home_url
        for flag in ("secure", "httpOnly"):
            if isinstance(cookie.get(flag), bool):
                params[flag] = cookie[flag]
        if not isinstance(params.get("secure"), bool):
            params["secure"] = True
        same_site = str(cookie.get("sameSite") or "").strip().lower()
        same_site = {"strict": "Strict", "lax": "Lax", "none": "None"}.get(same_site, same_site)
        if same_site in ("Strict", "Lax", "None"):
            params["sameSite"] = same_site
            if same_site == "None":
                params["secure"] = True
        # 过期时间：没有就补默认，否则写进去的只是 session cookie
        expires_ts, exp_note = _cookie_expires_for(cookie, now=now)
        if expires_ts and expires_ts > now:
            params["expires"] = float(expires_ts)
            if exp_note not in ("given", "max-age"):
                notes[params["name"]] = exp_note
        try:
            result = send_chrome_command(websocket_url, "Network.setCookie", params, timeout=10)
            payload = result.get("result") or {}
            if payload.get("success", True):
                written += 1
            else:
                failed.append((params["name"], str(payload.get("reason") or "rejected")[:80]))
        except Exception as exc:  # noqa: BLE001
            failed.append((params["name"], str(exc)[:80]))
    return written, failed, notes


def _readback_cookie_persistence(websocket_url, home_url, names, timeout=10):
    """注入后回读：确认关键登录 cookie 是持久的（session=false）还是只活在内存里。

    这是「登录态存不住」最直接的验收口径 —— 不看写入条数，看 session 标记。
    """
    wanted = set(names or ())
    try:
        response = send_chrome_command(websocket_url, "Network.getCookies",
                                       {"urls": [home_url]}, timeout=timeout)
        cookies = (response.get("result") or {}).get("cookies") or []
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:120], "items": []}
    items = []
    for ck in cookies:
        name = str(ck.get("name") or "")
        if wanted and name not in wanted:
            continue
        items.append({
            "name": name,
            "session": bool(ck.get("session")),
            "expires": ck.get("expires"),
            "domain": ck.get("domain"),
        })
    return {"ok": True, "items": items,
            "session_only": [i["name"] for i in items if i["session"]]}



XHS_LOGIN_PROBE_JS = r"""
(() => {
  const clean = (v) => String(v || '').replace(/\s+/g, ' ').trim();
  const host = (location.hostname || '').toLowerCase();
  const onXhs = /(^|\.)xiaohongshu\.com$/.test(host);
  let nickname = '', redId = '', guest = null;
  try {
    const u = (window.__INITIAL_STATE__ || {}).user || {};
    const info = u.userInfo || {};
    nickname = clean(info.nickname);
    redId = clean(info.red_id);
    guest = info.guest === undefined ? null : Boolean(info.guest);
  } catch (e) {}
  const body = String(document.body && document.body.innerText || '').slice(0, 3000);
  return JSON.stringify({
    on_xhs: onXhs,
    nickname: nickname,
    red_id: redId,
    guest: guest,
    has_login_btn: Boolean(document.querySelector('.login-btn')),
    login_wall: body.indexOf('登录后查看搜索结果') >= 0 || body.indexOf('登录后推荐更懂你的笔记') >= 0,
    url: location.href,
  });
})()
"""


def _xhs_login_state(websocket_url):
    """
    不导航、无副作用地读当前标签页的小红书登录态。

    为什么不用 cookie 名判断：小红书的 `web_session` 游客也有（实测游客串 38 位十六进制），
    按名字判断必然假阳性；而 `__INITIAL_STATE__.user.loggedIn` 游客也返回 true，也不能用。
    唯一可靠的组合是 `userInfo.nickname` / `red_id` 有没有值 + 页面上有没有登录按钮。

    返回值:
        {"checked": False} 表示当前标签页不在小红书域名下，无法判断（不是「未登录」）；
        {"checked": True, "logged_in": True/False/None}
    """
    try:
        raw = send_chrome_command(websocket_url, "Runtime.evaluate",
                                  {"expression": XHS_LOGIN_PROBE_JS, "returnByValue": True},
                                  timeout=8).get("result", {}).get("result", {}).get("value")
        state = json.loads(raw) if isinstance(raw, str) else {}
    except Exception as exc:  # noqa: BLE001
        return {"checked": False, "error": str(exc)[:120]}
    if not state.get("on_xhs"):
        return {"checked": False, "reason": "not_on_xiaohongshu", "state": state}
    nickname = str(state.get("nickname") or "").strip()
    if nickname:
        return {"checked": True, "logged_in": True, "account": nickname, "state": state}
    if state.get("has_login_btn") or state.get("login_wall"):
        return {"checked": True, "logged_in": False, "state": state}
    return {"checked": True, "logged_in": None, "state": state}


def _verify_xiaohongshu_login(websocket_url, timeout=18):
    """小红书登录态判定：**只认 userInfo.nickname**，不认「搜索页有卡片」。

    🔴 原来用「搜索页出现笔记卡片 = 已登录」，实测是假阳性：游客态搜索页也可能
    渲染出部分笔记，于是日志里一片 `logged_in: true`，实际抓到的是公共热门流 ——
    用户看到的就是「登录状态老是没有 / 抓的不像是我的号」。游客态还会在页面上明写
    「登录后查看搜索结果 / 登录后推荐更懂你的笔记」，那才是可靠的否定证据。
    """
    url = "https://www.xiaohongshu.com/search_result?keyword=AI&source=web_explore_feed&type=51"
    try:
        send_chrome_command(websocket_url, "Page.navigate", {"url": url}, timeout=10)
    except Exception:
        return {"ok": False, "logged_in": None, "reason": "navigate_failed"}
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        time.sleep(1.5)
        try:
            raw = send_chrome_command(websocket_url, "Runtime.evaluate",
                                      {"expression": XHS_LOGIN_PROBE_JS, "returnByValue": True},
                                      timeout=10).get("result", {}).get("result", {}).get("value")
            last = json.loads(raw) if isinstance(raw, str) else {}
        except Exception as exc:  # noqa: BLE001
            last = {"error": str(exc)[:120]}
            continue
        nickname = str(last.get("nickname") or "").strip()
        if nickname:
            return {"logged_in": True, "walled": False, "user": nickname, "state": last}
        if last.get("login_wall"):
            return {"logged_in": False, "walled": True, "state": last}
        if last.get("has_login_btn"):
            return {"logged_in": False, "walled": False, "state": last}
    # 等不到结论：宁可说不知道（None），也别降级成「已登录」
    return {"logged_in": None, "walled": False, "state": last}


def _verify_platform_login(websocket_url, home_url, platform, timeout=14):
    """在同一个标签页里导航到平台首页，等页面就绪后采样登录态。"""
    if platform == "xiaohongshu":
        result = _verify_xiaohongshu_login(websocket_url)
        result["challenge"] = False
        result["has_password_input"] = False
        return result
    script = COOKIE_VERIFY_JS % json.dumps(COOKIE_USER_SELECTORS.get(platform, ""))
    ws_url = websocket_url
    try:
        send_chrome_command(ws_url, "Page.navigate", {"url": home_url}, timeout=10)
    except Exception:
        # 嵌入版：导航失败就按「查不出来」返回，不再偷偷开一个新标签
        # （原来这里会 open_chrome_tab，开出来的标签没人关）
        return {"logged_in": None, "reason": "navigate_failed"}
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        time.sleep(1.5)
        try:
            response = send_chrome_command(
                ws_url, "Runtime.evaluate",
                {"expression": script, "returnByValue": True},
                timeout=10,
            )
            raw = ((response.get("result") or {}).get("result") or {}).get("value")
            state = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except Exception as exc:
            last = {"logged_in": None, "reason": str(exc)[:160]}
            continue
        last = state
        if state.get("logged_in") or state.get("has_password_input") or state.get("has_login_link"):
            break
    return last


@app.route("/api/discovery/cookie", methods=["POST"])
def inject_discovery_cookie():
    """粘贴 cookie 写入**当前活跃**的浏览器环境，然后打开平台首页验证是否登录成功。

    会改动登录态，访问控制与任务接口一致：本机/内网直接放行，其余需 X-API-Key（MIDEA_API_TOKEN）。
    """
    guard = _task_api_guard()
    if guard:
        return guard
    data = request.get_json() or {}
    platform = str(data.get("platform") or "").strip().lower()
    if platform not in PLATFORM_DISCOVERY_URLS:
        return jsonify({"detail": "不支持的发现平台: " + platform}), 400
    cookies = _parse_cookie_text(data.get("cookie"))
    if not cookies:
        return jsonify({"detail": "没解析到 cookie，请确认粘贴内容（支持 a=b; c=d / JSON 对象 / JSON 数组）"}), 400
    if discovery_jobs_running():
        return jsonify({"detail": "抓取任务进行中，先停止抓取再写入 cookie"}), 409

    home_url = PLATFORM_DISCOVERY_URLS.get(platform)
    default_domain = COOKIE_PLATFORM_DOMAINS.get(platform)
    # 关键登录 cookie 在不在，决定「注入再多条也不算登录」
    key_names = LOGIN_COOKIE_KEYS.get(platform, ())
    pasted_names = {str(c.get("name") or "") for c in cookies}
    missing_keys = [name for name in key_names if name not in pasted_names]

    created_page = None
    verify_page = None
    page = None
    persistence = {"ok": False, "items": [], "session_only": []}
    expiry_notes = {}
    written, rejected = 0, []
    try:
        # 复用浏览器里已有的标签注入（cookie 是浏览器级，跟哪个页面无关），
        # 只有浏览器没起来时才冷启动 —— 原来无条件 open_in_chrome("about:blank")，
        # 那个空白标签从此留在桌面上，用户看到的就是「怎么多了一个标签」。
        pages = []
        if chrome_debug_port_alive():
            try:
                pages = [p for p in get_chrome_pages()
                         if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
            except Exception:  # noqa: BLE001
                pages = []
        cold_start = not pages
        if cold_start:
            # 冷启动直接把平台首页当参数：这一页既是「注入的目标」也是「验证的页面」，
            # 不再额外开 about:blank 或第二个标签
            created_page = open_in_chrome(home_url)
            wait_for_chrome_debug_port(timeout=15)
            pages = [p for p in get_chrome_pages()
                     if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
        if not pages:
            return jsonify({"detail": "浏览器里没有可用标签页"}), 500
        page = pages[-1]
        ws_url = page["webSocketDebuggerUrl"]
        backup_path = _backup_platform_cookies(ws_url, home_url, platform)
        written, rejected, expiry_notes = _inject_platform_cookies(
            ws_url, cookies, default_domain, home_url=home_url)
        # 落盘验收：注入完立刻回读，看关键项还是不是 session cookie
        persistence = _readback_cookie_persistence(
            ws_url, home_url, set(pasted_names) | set(key_names))
        if cold_start:
            state = _verify_platform_login(ws_url, home_url, platform)
        else:
            # 浏览器本来就在跑：只读复用现有标签注入，验证另开一个临时标签，
            # 绝不能把用户正在用的标签（发帖编辑器之类）导航走
            verify_page = open_chrome_tab(home_url)
            state = _verify_platform_login(
                (verify_page or {}).get("webSocketDebuggerUrl") or ws_url, home_url, platform)
    except RuntimeError as exc:
        return jsonify({"detail": str(exc)}), 500
    finally:
        # 只关「为验证临时开的」那个标签；冷启动的那一页留着（关掉 Chrome 就只剩空白窗）
        if verify_page and verify_page.get("id"):
            try:
                close_chrome_page(verify_page, reason="cookie_inject_cleanup", delay=0)
            except Exception:  # noqa: BLE001
                pass

    logged_in = state.get("logged_in")
    account = state.get("user") or ""
    key_hint = "缺少关键登录 cookie：%s（document.cookie 读不到 HttpOnly 的项，请用 F12 → Application → Cookies 复制整行）" % "、".join(missing_keys)
    if logged_in:
        msg = "已写入 %d 条 cookie，检测到已登录%s" % (written, ("（" + account + "）") if account else "")
    elif missing_keys:
        msg = "已写入 %d 条 cookie，但%s" % (written, key_hint)
    elif state.get("challenge"):
        msg = "已写入 %d 条 cookie，但平台弹了验证码/风控页，需要在本机 Chrome 窗口里人工过一次" % written
    elif state.get("has_password_input"):
        msg = "已写入 %d 条 cookie，但页面仍是登录表单，cookie 可能过期或不属于该账号" % written
    else:
        msg = "已写入 %d 条 cookie，但没找到账号证据，无法确认登录态，请到本机 Chrome 窗口里确认" % written
    if rejected:
        msg += "；另有 %d 条被浏览器拒绝（%s）" % (
            len(rejected), "、".join(name for name, _r in rejected[:4]))
    # 登录态能不能活过浏览器重启 —— 这才是「下次抓又要登录」的判定口径
    session_only = persistence.get("session_only") or []
    if session_only:
        msg += "；⚠️ %s 仍是会话级 cookie（没写进磁盘），关掉浏览器就会掉，请重新粘贴一次" % "、".join(session_only[:4])
    elif persistence.get("items"):
        msg += "；登录 cookie 已持久化（%d 条带过期时间，重启浏览器仍在）" % len(persistence["items"])
    if expiry_notes:
        stale = [name for name, note in expiry_notes.items() if note in ("expired", "unparsed")]
        if stale:
            msg += "；粘贴的过期时间无效已按默认有效期处理：%s" % "、".join(stale[:4])
    app_log("info", "discovery.cookie_injected", platform=platform, written=written,
            rejected=len(rejected), missing=missing_keys, logged_in=logged_in,
            session_only=session_only, persistent=len(persistence.get("items") or []),
            expiry_notes=expiry_notes)

    # 注入用的临时标签已在 finally 里关掉（created_tab 的旧逻辑已合并过去）

    return jsonify({
        "ok": bool(logged_in),
        "platform": platform,
        "platform_name": PLATFORM_NAMES.get(platform, platform),
        "cookie_count": len(cookies),
        "written": written,
        "rejected": [{"name": name, "reason": reason} for name, reason in rejected],
        "missing_keys": missing_keys,
        "logged_in": logged_in,
        "account": account,
        "evidence": state,
        "persistence": persistence,
        "expiry_notes": expiry_notes,
        "backup_file": backup_path,
        "profile_key": current_chrome_profile_key(),
        "msg": msg,
    })


# ── 当前平台的登录态（只查 cookie，不打开页面，快且无副作用）────────────────────
SESSION_COOKIE_NAMES = {
    "instagram": ("sessionid",),
    "reddit": ("reddit_session", "token_v2"),
    "x": ("auth_token",),
    "tiktok": ("sessionid",),
    "product_hunt": ("_product_hunt_session",),
    # 国内平台：只保留能区分「游客/登录」的 cookie。
    # 小红书/头条/抖音的 web_session 游客也有，不能当登录依据（会假阳性），宁可不判
    "bilibili": ("SESSDATA",),
    "weibo": ("SUB",),
    "douban": ("dbcl2",),
}


@app.route("/api/discovery/session", methods=["GET"])
def discovery_session_status():
    """按关键登录 cookie 判断当前浏览器环境在某平台是否已登录。"""
    platform = str(request.args.get("platform") or "").strip().lower()
    if platform not in PLATFORM_DISCOVERY_URLS:
        return jsonify({"detail": "不支持的发现平台: " + platform}), 400
    home_url = PLATFORM_DISCOVERY_URLS.get(platform)
    key_names = set(SESSION_COOKIE_NAMES.get(platform, ()))
    if not chrome_debug_port_alive():
        return jsonify({"ok": True, "platform": platform, "running": False,
                        "logged_in": False, "profile_key": None, "matched": []})
    try:
        pages = [p for p in get_chrome_pages()
                 if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
        if not pages:
            return jsonify({"ok": True, "platform": platform, "running": True,
                            "logged_in": False, "profile_key": current_chrome_profile_key(), "matched": []})
        response = send_chrome_command(
            pages[0]["webSocketDebuggerUrl"], "Network.getCookies",
            {"urls": [home_url]}, timeout=8,
        )
        cookies = (response.get("result") or {}).get("cookies") or []
    except Exception as exc:
        return jsonify({"ok": False, "platform": platform, "detail": str(exc)[:160]}), 500
    names = {c.get("name") for c in cookies}
    matched = sorted(key_names & names)
    # 小红书没有可靠的登录 cookie 名（游客也有 web_session），只能看页面：读当前标签页的
    # __INITIAL_STATE__.user.userInfo + 有没有登录按钮。不导航，所以刷新状态不会跳走用户的页面。
    if platform == "xiaohongshu":
        # 🔴 只能读「本来就停在小红书」的那个标签页：用 pages[0] 的话，用户当前停在别的站点时
        # `_xhs_login_state` 读不到 __INITIAL_STATE__，会被算成「未登录」——用户看到的就是
        # 「明明登录着，状态却老是没有」。一个平台标签都没有时如实返回 None（未检测），别造假。
        domain = COOKIE_PLATFORM_DOMAINS.get(platform, ".xiaohongshu.com").lstrip(".")
        target = next((p for p in pages if domain and domain in (p.get("url") or "")), None)
        if target:
            probe = _xhs_login_state(target["webSocketDebuggerUrl"])
            if probe.get("checked"):
                logged_in = probe.get("logged_in")
                return jsonify({
                    "ok": True,
                    "platform": platform,
                    "running": True,
                    "logged_in": logged_in,
                    "account": probe.get("account") or "",
                    "profile_key": current_chrome_profile_key(),
                    "matched": ["web_session"] if logged_in else [],
                    "cookie_count": len(cookies),
                    "verify": "page",
                    "detail": probe.get("state"),
                })
        return jsonify({
            "ok": True,
            "platform": platform,
            "running": True,
            "logged_in": None,
            "profile_key": current_chrome_profile_key(),
            "matched": sorted(key_names & names),
            "cookie_count": len(cookies),
            "verify": "page",
            "detail": {"reason": "no_tab_on_platform",
                       "hint": "先点「打开登录页」把小红书切到前台，再看登录态"},
        })
    return jsonify({
        "ok": True,
        "platform": platform,
        "running": True,
        "logged_in": bool(matched),
        "profile_key": current_chrome_profile_key(),
        "matched": matched,
        "cookie_count": len(cookies),
    })


@app.route("/api/discovery/cookie/clear", methods=["POST"])
def clear_discovery_cookie():
    """清掉某平台在当前浏览器环境里的 cookie（先备份），用于换号/登录态失效重登。"""
    guard = _task_api_guard()
    if guard:
        return guard
    data = request.get_json(silent=True) or {}
    platform = str(data.get("platform") or "").strip().lower()
    if platform not in PLATFORM_DISCOVERY_URLS:
        return jsonify({"detail": "不支持的发现平台: " + platform}), 400
    if discovery_jobs_running():
        return jsonify({"detail": "抓取任务进行中，先停止抓取再清除 cookie"}), 409
    home_url = PLATFORM_DISCOVERY_URLS.get(platform) or PLATFORM_LOGIN_URLS.get(platform)
    if not home_url:
        return jsonify({"detail": "该平台没有配置首页地址"}), 400
    try:
        pages = [p for p in get_chrome_pages()
                 if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
        if not pages:
            return jsonify({"detail": "浏览器里没有可用标签页"}), 500
        ws_url = pages[0]["webSocketDebuggerUrl"]
        backup_path = _backup_platform_cookies(ws_url, home_url, platform)
        urls = []
        for candidate in (home_url, PLATFORM_LOGIN_URLS.get(platform), PLATFORM_CREATOR_URLS.get(platform)):
            if candidate and candidate not in urls:
                urls.append(candidate)
        response = send_chrome_command(ws_url, "Network.getCookies", {"urls": urls}, timeout=10)
        cookies = (response.get("result") or {}).get("cookies") or []
        removed = 0
        for cookie in cookies:
            params = {"name": str(cookie.get("name") or ""), "domain": str(cookie.get("domain") or "")}
            if not params["name"] or not params["domain"]:
                continue
            if cookie.get("path"):
                params["path"] = cookie["path"]
            try:
                send_chrome_command(ws_url, "Network.deleteCookies", params, timeout=8)
                removed += 1
            except Exception:
                continue
    except RuntimeError as exc:
        return jsonify({"detail": str(exc)}), 500
    app_log("info", "discovery.cookie_cleared", platform=platform, removed=removed)
    return jsonify({
        "ok": True,
        "platform": platform,
        "platform_name": PLATFORM_NAMES.get(platform, platform),
        "removed": removed,
        "backup_file": backup_path,
        "msg": "已清除 %d 条 cookie%s" % (removed, ("，备份在 " + os.path.basename(backup_path)) if backup_path else ""),
    })


@app.route("/api/discovery/quota", methods=["GET"])
def discovery_quota():
    """当前账号在当前平台的今日抓取配额。"""
    platform = str(request.args.get("platform") or "").strip().lower()
    if platform not in PLATFORM_DISCOVERY_URLS:
        return jsonify({"detail": "不支持的发现平台: " + platform}), 400
    account_id = _profile_account_id(current_chrome_profile_key())
    snapshot = scrape_quota_snapshot(account_id, platform)
    snapshot["ok"] = True
    snapshot["profile_key"] = current_chrome_profile_key()
    return jsonify(snapshot)


# ── 媒体图片代理：海外 CDN 直连不通，统一由后端走代理转发 ──────────────────────
MEDIA_PROXY_ALLOWED_HOSTS = (
    "cdninstagram.com", "fbcdn.net", "instagram.com",
    "tiktokcdn.com", "tiktokcdn-us.com", "ibyteimg.com",
    "redd.it", "redditmedia.com", "reddituploads.com", "redditstatic.com",
    "twimg.com", "x.com", "twitter.com",
    "ytimg.com", "ggpht.com", "googleusercontent.com",
    "producthunt.com", "imgix.net", "medium.com", "cloudfront.net",
    # 国内平台
    "xhscdn.com", "xiaohongshu.com",
    "hdslb.com", "bilibili.com",
    "douyinpic.com", "douyinstatic.com", "byteimg.com",
    "toutiaoimg.com", "pstatp.com", "sinaimg.cn", "zhimg.com",
)

# 🔴 图床都验 Referer。原来统一写死 instagram，小红书/头条这些直接 403，
#    前端就只剩一个灰色方块 —— 抓到图但看不见，很容易被当成「没抓到」。
MEDIA_REFERER_BY_HOST = (
    ("xhscdn.com", "https://www.xiaohongshu.com/"),
    ("xiaohongshu.com", "https://www.xiaohongshu.com/"),
    ("hdslb.com", "https://www.bilibili.com/"),
    ("bilibili.com", "https://www.bilibili.com/"),
    ("douyinpic.com", "https://www.douyin.com/"),
    ("douyinstatic.com", "https://www.douyin.com/"),
    ("byteimg.com", "https://www.douyin.com/"),
    ("toutiaoimg.com", "https://www.toutiao.com/"),
    ("pstatp.com", "https://www.toutiao.com/"),
    ("sinaimg.cn", "https://weibo.com/"),
    ("zhimg.com", "https://www.zhihu.com/"),
)


def _media_referer_for(url):
    """按目标图床选 Referer；选不对就是一水儿 403。"""
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        host = ""
    for suffix, referer in MEDIA_REFERER_BY_HOST:
        if host == suffix or host.endswith("." + suffix):
            return referer
    return "https://www.instagram.com/"



def _media_proxy_allowed(url):
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return any(host == item or host.endswith("." + item) for item in MEDIA_PROXY_ALLOWED_HOSTS)


MEDIA_CACHE_DIR = os.path.join(DATA_DIR, "media-cache")
MEDIA_CACHE_TTL = 3 * 24 * 3600
MEDIA_EXT_BY_TYPE = {
    "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png",
    "image/webp": ".webp", "image/gif": ".gif", "video/mp4": ".mp4",
}


def _media_cache_path(url):
    key = hashlib.sha1(url.encode("utf-8")).hexdigest()
    return os.path.join(MEDIA_CACHE_DIR, key)


def _media_cache_read(url):
    base = _media_cache_path(url)
    for ext in set(MEDIA_EXT_BY_TYPE.values()):
        path = base + ext
        try:
            if os.path.exists(path) and (time.time() - os.path.getmtime(path)) < MEDIA_CACHE_TTL:
                with open(path, "rb") as fh:
                    return fh.read(), ext
        except Exception:
            continue
    return None, ""


def _media_cache_write(url, payload, ext):
    try:
        if not os.path.isdir(MEDIA_CACHE_DIR):
            os.makedirs(MEDIA_CACHE_DIR)
        with open(_media_cache_path(url) + ext, "wb") as fh:
            fh.write(payload)
    except Exception:
        pass


def _browser_fetch_media(url, timeout=15):
    """后端拉不到时，借桌面 Chrome 取图（国内 CDN 只有浏览器能出去）。

    做法：新开一个标签页导航到图片地址，用 Network.getResponseBody 读原始字节，
    不受 CORS 限制。取完立即关掉标签页。
    """
    import base64
    import websocket

    page = None
    ws = None
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(
            "http://127.0.0.1:%d/json/new?%s" % (CHROME_REMOTE_DEBUGGING_PORT, urllib.parse.quote(url, safe=":/?=&!")),
            method="PUT",
        )
        page = json.loads(opener.open(req, timeout=8).read().decode("utf-8"))
        ws = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=timeout)
        ws.send(json.dumps({"id": 1, "method": "Network.enable", "params": {"maxTotalBufferSize": 52428800}}))
        ws.send(json.dumps({"id": 2, "method": "Network.setCacheDisabled", "params": {"cacheDisabled": True}}))
        ws.send(json.dumps({"id": 3, "method": "Page.enable"}))
        ws.send(json.dumps({"id": 4, "method": "Page.navigate", "params": {"url": url}}))
        request_id = None
        content_type = "image/jpeg"
        deadline = time.time() + timeout
        body_asked = False
        while time.time() < deadline:
            try:
                message = json.loads(ws.recv())
            except Exception:
                break
            method = message.get("method")
            params = message.get("params") or {}
            if method == "Network.responseReceived":
                response = params.get("response") or {}
                if str(response.get("url") or "") == url:
                    request_id = params.get("requestId")
                    content_type = str(response.get("mimeType") or content_type)
            elif method == "Network.loadingFinished" and request_id and params.get("requestId") == request_id and not body_asked:
                body_asked = True
                ws.send(json.dumps({"id": 5, "method": "Network.getResponseBody", "params": {"requestId": request_id}}))
            elif message.get("id") == 5:
                result = message.get("result") or {}
                body = result.get("body") or ""
                data = base64.b64decode(body) if result.get("base64Encoded") else body.encode("utf-8")
                if data:
                    return data, content_type
                return None, ""
        return None, ""
    except Exception:
        return None, ""
    finally:
        try:
            if ws is not None:
                ws.close()
        except Exception:
            pass
        try:
            if page is not None:
                urllib.request.urlopen(
                    "http://127.0.0.1:%d/json/close/%s" % (CHROME_REMOTE_DEBUGGING_PORT, page.get("id")),
                    timeout=3,
                ).read()
        except Exception:
            pass


@app.route("/api/favorites", methods=["GET"])
def favorites_list():
    try:
        limit = int(request.args.get("limit") or 100)
        offset = int(request.args.get("offset") or 0)
    except Exception:
        limit, offset = 100, 0
    items, total = list_favorites(limit=limit, offset=offset)
    return jsonify({"ok": True, "items": items, "total": total,
                    "urls": favorite_urls() if not offset else []})


@app.route("/api/favorites", methods=["POST"])
def favorites_add():
    data = request.get_json(silent=True) or {}
    post = data.get("post") or {}
    if not isinstance(post, dict) or not post.get("url"):
        return jsonify({"ok": False, "detail": "缺少帖子链接"}), 400
    try:
        fav_id = add_favorite(post, platform=str(data.get("platform") or ""))
    except ValueError as exc:
        return jsonify({"ok": False, "detail": str(exc)}), 400
    app_log("info", "favorite.added", url=str(post.get("url"))[:120], id=fav_id)
    return jsonify({"ok": True, "id": fav_id, "urls": favorite_urls()})


@app.route("/api/favorites/<int:fav_id>", methods=["DELETE"])
def favorites_delete(fav_id):
    if not delete_favorite(fav_id):
        return jsonify({"ok": False, "detail": "收藏不存在"}), 404
    return jsonify({"ok": True, "urls": favorite_urls()})


@app.route("/api/settings/insight", methods=["GET"])
def insight_settings_get():
    """AI 分析相关运行参数（页面「模型管理」可改，改完立即生效）。"""
    cfg = insight_llm_config()
    return jsonify({"ok": True, "settings": {
        "enabled": insight_enabled(),
        "model": cfg.get("model"),
        "workers": insight_workers(),
        "max_per_job": insight_max_per_job(),
    }})


@app.route("/api/settings/insight", methods=["POST"])
def insight_settings_post():
    data = request.get_json(silent=True) or {}
    if "enabled" in data:
        set_setting("summary_enabled", "1" if data.get("enabled") else "0")
    if "model" in data:
        set_setting("llm_model", str(data.get("model") or "").strip())
    if "workers" in data:
        try:
            workers = max(1, min(10, int(data.get("workers"))))
        except Exception:
            return jsonify({"ok": False, "detail": "workers 必须是 1~10 的整数"}), 400
        set_setting("insight_workers", str(workers))
    if "max_per_job" in data:
        try:
            max_per_job = max(1, min(200, int(data.get("max_per_job"))))
        except Exception:
            return jsonify({"ok": False, "detail": "max_per_job 必须是 1~200 的整数"}), 400
        set_setting("insight_max_per_job", str(max_per_job))
    return insight_settings_get()


@app.route("/api/media/proxy", methods=["GET"])
def media_proxy():
    """把海外 CDN 图片转给当前浏览器（后端进程走 .env 里的代理出口）。"""
    url = str(request.args.get("url") or "").strip()
    if not _media_proxy_allowed(url):
        return jsonify({"detail": "不支持的媒体地址"}), 400
    cached, cached_ext = _media_cache_read(url)
    if cached:
        response = Response(cached, status=200, mimetype="image/" + cached_ext.lstrip(".").replace("jpg", "jpeg"))
        response.headers["Cache-Control"] = "public, max-age=86400"
        response.headers["X-Media-Cache"] = "hit"
        return response
    last_error = ""
    upstream = None
    referer = _media_referer_for(url)
    for attempt in range(3):
        try:
            upstream = requests.get(
                url, timeout=15, stream=True,
                headers={"User-Agent": "Mozilla/5.0", "Referer": referer},
            )
            if upstream.status_code < 400:
                break
            last_error = "上游返回 %d" % upstream.status_code
        except Exception as exc:
            last_error = "拉取失败: " + str(exc)[:120]
            upstream = None
        time.sleep(0.4 * (attempt + 1))
    if upstream is None or upstream.status_code >= 400:
        # 国内 CDN（小红书/B站等）后端出不去，退回用浏览器取图
        data, browser_type = _browser_fetch_media(url)
        if data:
            ext = MEDIA_EXT_BY_TYPE.get(browser_type, ".jpg")
            _media_cache_write(url, data, ext)
            response = Response(data, status=200, mimetype=browser_type or "image/jpeg")
            response.headers["Cache-Control"] = "public, max-age=86400"
            response.headers["X-Media-Cache"] = "browser"
            return response
        return jsonify({"detail": last_error or "拉取失败"}), 502
    content_type = (upstream.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip().lower()
    ext = MEDIA_EXT_BY_TYPE.get(content_type, ".jpg")
    _media_cache_write(url, upstream.content, ext)
    response = Response(upstream.content, status=200, mimetype=content_type)
    response.headers["Cache-Control"] = "public, max-age=86400"
    response.headers["X-Media-Cache"] = "miss"
    return response
