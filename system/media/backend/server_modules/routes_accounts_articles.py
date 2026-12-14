# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.

def row_to_dict(row):
    return dict(row) if row else None


def rows_to_list(rows):
    return [dict(r) for r in rows]


# 注意别叫 _to_int：settings_human 里已经有一个同名（且参数名不同）的，
# 这些模块都是 exec 进同一个命名空间，重名会把那边的调用带崩
def _clamp_int(value, fallback, min_value=None, max_value=None):
    try:
        num = int(float(value))
    except Exception:
        num = int(fallback)
    if min_value is not None:
        num = max(int(min_value), num)
    if max_value is not None:
        num = min(int(max_value), num)
    return num


# ── 前端静态文件 ─────────────────────────────────────────────────────────────
@app.route("/")
def serve_index():
    resp = send_from_directory(FRONTEND_DIR, "index.html")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@app.route("/api/platforms/open-home", methods=["POST"])
def api_open_platform_home():
    """在专用 Chrome 里打开某个平台的消费端首页（普通用户刷内容那个页面）。

    说明:
        用专用 Chrome 而不是默认浏览器，是为了带上这个 profile 里已有的登录态，
        打开就是登录状态下的信息流，不用再扫码。
    """
    data = request.get_json(silent=True) or {}
    platform = str(data.get("platform") or "").strip()
    url = PLATFORM_HOME_URLS.get(platform)
    if not url:
        return jsonify({"ok": False, "detail": "暂未配置该平台的首页地址: %s" % platform}), 400
    try:
        open_in_chrome(url)
    except Exception as exc:
        return jsonify({"ok": False, "detail": "打开失败: %s" % exc}), 500
    app_log("info", "platform.open_home", platform=platform, url=url)
    return jsonify({"ok": True, "platform": platform, "url": url})


@app.route("/api/chrome/stats", methods=["GET", "DELETE"])
def api_chrome_stats():
    """浏览器打开次数统计：GET 查询，DELETE 清零重新计数。

    说明:
        2026-10-14 加的。起因：日志里出现 132 次 `opened_baijiahao` 对 75 次
        `chrome.browser_closed` —— 每发完一篇百家号就把整个自动化 Chrome 关掉，
        下一篇再冷启动一遍。这个接口用来量化各原因（new_tab / cold_start）的占比、
        kill_existing（端口不通被迫杀进程重启）的次数，以及「预约关闭」的取消率。
        验收优化效果只看一个数：cold_start 占比下降。
    """
    if request.method == "DELETE":
        with CHROME_OPEN_STATS_LOCK:
            for key in ("total", "scheduled_close", "cancelled_close", "closed", "kill_existing"):
                CHROME_OPEN_STATS[key] = 0
            CHROME_OPEN_STATS["by_mode"] = {}
            CHROME_OPEN_STATS["by_host"] = {}
            CHROME_OPEN_STATS["opens"] = []
            CHROME_OPEN_STATS["started_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        app_log("info", "chrome.stats_reset")
        return jsonify({"ok": True, "msg": "统计已清零", "stats": chrome_open_stats()})
    return jsonify({"ok": True, "stats": chrome_open_stats()})


@app.route("/<path:filename>")
def serve_static(filename):
    """前端静态文件。

    说明:
        HTML 必须不缓存（页面天天在改），但图片/图标/字体这些要给长缓存。
        Flask 默认不带 max_age 时发的是 `Cache-Control: no-cache`，
        于是每次切到账号管理，十几张平台图标全部重新走一遍校验请求——
        实测单张只要 3~24ms，可十九张每次切 tab 都重来，观感就是「图标加载很慢」。
        这些图标是按文件名固定的，换图改文件名即可，缓存一周没有风险。
    """
    is_asset = filename.rsplit(".", 1)[-1].lower() in (
        "png", "jpg", "jpeg", "gif", "webp", "svg", "ico", "woff", "woff2", "ttf")
    resp = send_from_directory(FRONTEND_DIR, filename, max_age=(604800 if is_asset else None))
    if filename.endswith(".html"):
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
    return resp


# ══════════════════════════════════════════════════════════════════════════════
# 账号 API
# ══════════════════════════════════════════════════════════════════════════════
@app.route("/api/accounts/platforms")
def list_platforms():
    return jsonify([
        {
            "value": k,
            "label": v,
            "login_url": PLATFORM_LOGIN_URLS.get(k),
            "creator_url": PLATFORM_CREATOR_URLS.get(k),
            "icon_url": PLATFORM_ICON_URLS.get(k),
            "group": PLATFORM_GROUPS.get(k, "overseas"),
            "group_label": PLATFORM_GROUP_LABELS.get(PLATFORM_GROUPS.get(k, "overseas"), "海外平台"),
        }
        for k, v in PLATFORM_NAMES.items()
    ])


@app.route("/api/accounts/creator-center", methods=["POST"])
def open_creator_center():
    data = request.get_json() or {}
    platform = data.get("platform")
    if platform not in PLATFORM_NAMES:
        return jsonify({"detail": "未知平台"}), 400
    creator_url = PLATFORM_CREATOR_URLS.get(platform)
    if not creator_url:
        return jsonify({"detail": "暂未配置该平台创作者中心地址"}), 400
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
    """
    打开指定账号所属平台的登录页面，供用户在 Chrome 中完成真人登录。

    参数:
        account_id: 账号主键 ID。

    返回值:
        Flask JSON 响应，成功时包含浏览器、登录地址、平台和账号信息。

    异常:
        本接口不向外抛出异常；Chrome 启动失败会转换为 500 JSON 错误。
    """
    with get_db() as conn:
        account = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
    if not account:
        return jsonify({"detail": "账号不存在"}), 404

    platform = account["platform"]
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
        "account_id": account_id,
        "msg": "已打开登录页面，请在 Chrome 中完成真人登录",
    })


@app.route("/api/accounts/login-test", methods=["POST"])
def login_test():
    """
    打开指定平台的登录测试页面，默认用于百家号登录联调。

    参数:
        无路径参数；请求体可传 platform 指定平台，默认 baijiahao。

    返回值:
        Flask JSON 响应，成功时包含浏览器、登录地址和平台信息。

    异常:
        本接口不向外抛出异常；Chrome 启动失败会转换为 500 JSON 错误。
    """
    data = request.get_json() or {}
    platform = data.get("platform", "baijiahao")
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


@app.route("/api/tasks/publish-test", methods=["POST"])
def publish_test():
    """
    打开指定平台的发布测试页面，默认用于百家号发帖测试。

    参数:
        无路径参数；请求体可传 platform 指定平台，默认 baijiahao。

    返回值:
        Flask JSON 响应，成功时包含浏览器、发布页地址、登录态目录和 QPS 限流信息。

    异常:
        本接口不向外抛出异常；平台未配置或 Chrome 启动失败会转换为 JSON 错误。
    """
    data = request.get_json() or {}
    platform = data.get("platform", "baijiahao")
    try:
        result = open_publish_page(platform)
    except ValueError as exc:
        return jsonify({"detail": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"detail": str(exc)}), 500
    return jsonify({
        **result,
        "platform": platform,
        "platform_name": PLATFORM_NAMES.get(platform, platform),
        "msg": "已按 1 QPS 限流打开发布页；如未跳登录页则说明登录态复用成功",
    })


@app.route("/api/tasks/baijiahao/click-graphic", methods=["POST"])
def click_baijiahao_graphic():
    """
    在已打开的百家号页面中模拟手动点击“图文”入口。

    参数:
        无。

    返回值:
        Flask JSON 响应，成功时包含被点击文本、页面 URL 和点击坐标。

    异常:
        本接口不向外抛出异常；调试端口不可用或找不到入口时返回 JSON 错误。
    """
    try:
        result = click_baijiahao_graphic_tab()
    except RuntimeError as exc:
        return jsonify({"detail": str(exc)}), 500
    return jsonify({
        **result,
        "msg": "已模拟鼠标点击百家号图文入口",
    })


@app.route("/api/tasks/baijiahao/fill-test", methods=["POST"])
def fill_baijiahao_test_article():
    """
    使用本地模拟稿测试百家号写稿流程，写入前先执行风控、字数和排版校验。

    参数:
        无路径参数；请求体可选 article_path、rule_path、dry_run。

    返回值:
        Flask JSON 响应，包含解析后的文章、审核结果，以及写入结果或阻断原因。

    异常:
        本接口不向外抛出异常；文件、审核或页面写入错误会转换为 JSON 错误。
    """
    data = request.get_json() or {}
    article_path = data.get("article_path") or DEFAULT_TEST_ARTICLE_PATH
    rule_path = data.get("rule_path") or DEFAULT_RULE_PATH
    dry_run = bool(data.get("dry_run", False))
    try:
        article = parse_article_text(read_text_file(article_path))
        rule_text = read_text_file(rule_path)
        audit = audit_article_before_publish(article, rule_text)
        if not audit["passed"]:
            return jsonify({
                "ok": False,
                "blocked": True,
                "article": article,
                "audit": audit,
                "msg": "发布前审核未通过，已阻止写入和发布",
            }), 400
        if dry_run:
            return jsonify({
                "ok": True,
                "blocked": False,
                "article": article,
                "audit": audit,
                "msg": "发布前审核通过，dry_run 未写入页面",
            })
        fill_result = fill_baijiahao_article(article)
    except (OSError, ValueError, RuntimeError) as exc:
        return jsonify({"detail": str(exc)}), 500
    return jsonify({
        "ok": True,
        "blocked": False,
        "article": article,
        "audit": audit,
        "fill_result": fill_result,
        "msg": "已通过发布前审核，并写入百家号编辑器；未点击最终发布按钮",
    })



@app.route("/api/tasks/baijiahao/publish-now", methods=["POST"])
def publish_baijiahao_now():
    """
    对已写入内容的百家号编辑页执行最终发布点击。

    参数:
        无。

    返回值:
        Flask JSON 响应，包含点击结果与 QPS 限流信息。

    异常:
        本接口不向外抛出异常；找不到发布按钮或点击失败时返回 JSON 错误。
    """
    try:
        result = click_baijiahao_publish_button()
    except RuntimeError as exc:
        return jsonify({"detail": str(exc)}), 500
    return jsonify({
        **result,
        "msg": "已按 1 QPS 限流模拟点击百家号发布按钮",
    })


@app.route("/api/tasks/weixin/fill-article", methods=["POST"])
def fill_weixin_article_endpoint():
    """
    将指定文章写入微信公众号图文编辑器，可选择保存草稿或发布。

    参数:
        请求体支持 article_id、action(draft/publish/fill)、risk_level。

    返回值:
        Flask JSON 响应，包含填稿与提交结果。

    异常:
        本接口不向外抛出异常；文章不存在、登录态缺失或页面写入失败会返回 JSON 错误。
    """
    data = request.get_json() or {}
    article_id = data.get("article_id")
    action = data.get("action") or "draft"
    risk_level = data.get("risk_level") or DEFAULT_RISK_LEVEL
    if action not in ("fill", "draft", "publish"):
        return jsonify({"detail": "action 仅支持 fill/draft/publish"}), 400
    with get_db() as conn:
        row = conn.execute("SELECT * FROM articles WHERE id=?", (article_id,)).fetchone()
    if not row:
        return jsonify({"detail": "文章不存在"}), 404
    article = {
        "id": row["id"],
        "title": row["title"] or "",
        "content": row["content"] or "",
        "summary": row["summary"] or "",
    }
    attach_body_materials_to_article(article, article_id=row["id"])
    try:
        if action == "fill":
            open_publish_page("weixin")
            result = fill_weixin_article(article, risk_level=risk_level)
            return jsonify({
                "ok": True,
                "article": row_to_dict(row),
                "fill_result": result,
                "msg": "已写入微信公众号编辑器，未提交",
            })
        result = publish_weixin_article(article, action=action, risk_level=risk_level)
    except RuntimeError as exc:
        status = 400 if "禁止生成或发布" in str(exc) else 500
        return jsonify({"detail": str(exc), "article": row_to_dict(row), "blocked": status == 400}), status
    msg = "已写入微信公众号并保存草稿" if action == "draft" else "已写入微信公众号并尝试发布"
    if (result.get("submit_result") or {}).get("manual_required"):
        msg += "；当前需要人工扫码、管理员确认或页面复核"
    return jsonify({
        "ok": True,
        "article": row_to_dict(row),
        "result": result,
        "msg": msg,
    })


@app.route("/api/accounts", methods=["GET"])
def list_accounts():
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM accounts ORDER BY created_at DESC"
        ).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["platform_name"] = PLATFORM_NAMES.get(d["platform"], d["platform"])
        d["group"] = PLATFORM_GROUPS.get(d["platform"], "overseas")
        d["group_label"] = PLATFORM_GROUP_LABELS.get(d["group"], "海外平台")
        result.append(d)
    return jsonify(result)


@app.route("/api/accounts", methods=["POST"])
def create_account():
    data = request.get_json()
    platform = data.get("platform", "").strip()
    username  = data.get("username", "").strip()
    nickname  = data.get("nickname", "").strip() or None

    if platform not in PLATFORM_NAMES:
        return jsonify({"detail": "不支持的平台: " + platform}), 400
    if not username:
        return jsonify({"detail": "账号不能为空"}), 400

    try:
        with get_db() as conn:
            cur = conn.execute(
                "INSERT INTO accounts (platform, nickname, username) VALUES (?,?,?)",
                (platform, nickname, username)
            )
            conn.commit()
            row = conn.execute("SELECT * FROM accounts WHERE id=?", (cur.lastrowid,)).fetchone()
        d = dict(row)
        d["platform_name"] = PLATFORM_NAMES.get(d["platform"], d["platform"])
        d["group"] = PLATFORM_GROUPS.get(d["platform"], "overseas")
        d["group_label"] = PLATFORM_GROUP_LABELS.get(d["group"], "海外平台")
        return jsonify(d), 201
    except sqlite3.IntegrityError:
        return jsonify({"detail": "该平台账号已存在"}), 400


@app.route("/api/accounts/<int:account_id>", methods=["DELETE"])
def delete_account(account_id):
    with get_db() as conn:
        conn.execute("DELETE FROM accounts WHERE id=?", (account_id,))
        conn.commit()
    return jsonify({"ok": True})


# ══════════════════════════════════════════════════════════════════════════════
# 文章 API
# ══════════════════════════════════════════════════════════════════════════════
ARTICLE_SUMMARY_PLATFORM_ALIASES = {
    "百家号": "baijiahao",
    "微信公众号": "weixin",
    "微信公众平台": "weixin",
    "微信": "weixin",
    "今日头条": "toutiao",
    "头条文章": "toutiao",
    "微头条": "toutiao_micro",
}


def article_analytics_platform(platform):
    return "toutiao" if platform == "toutiao_micro" else platform


def article_platform_label(platform):
    if platform == "toutiao_micro":
        return "微头条"
    if platform == "toutiao":
        return "头条文章"
    return PLATFORM_NAMES.get(platform, platform)


def infer_article_platforms_from_summary(summary):
    text = str(summary or "")
    platforms = []
    for label, platform in ARTICLE_SUMMARY_PLATFORM_ALIASES.items():
        if ("热点点评 - " + label) in text and platform not in platforms:
            platforms.append(platform)
    return platforms


def build_platform_map(conn, rows):
    """一次算出每篇文章关联了哪些平台。

    四个来源：publish_tasks（走账号平台）、hotspot_publish_queue 的目标平台、
    article_metrics 记录过数据的平台，最后再按 summary 里的「热点点评 - X」反推。
    列表筛选和列表展示共用这一段，保证「筛出来的」和「看到的」是同一套口径。
    """
    article_ids = [r["id"] for r in rows if r.get("id")]
    platform_map = {article_id: [] for article_id in article_ids}
    if not article_ids:
        return platform_map
    placeholders = ",".join(["?"] * len(article_ids))

    task_rows = conn.execute(
        """
        SELECT pt.article_id, ac.platform
        FROM publish_tasks pt
        JOIN accounts ac ON ac.id=pt.account_id
        WHERE pt.article_id IN (%s)
        """ % placeholders,
        article_ids,
    ).fetchall()
    queue_rows = conn.execute(
        """
        SELECT article_id, target_platform AS platform
        FROM hotspot_publish_queue
        WHERE article_id IN (%s) AND COALESCE(target_platform,'')!=''
        """ % placeholders,
        article_ids,
    ).fetchall()
    metric_rows = conn.execute(
        """
        SELECT article_id, platform
        FROM article_metrics
        WHERE article_id IN (%s) AND COALESCE(platform,'')!=''
        """ % placeholders,
        article_ids,
    ).fetchall()

    for row in list(task_rows) + list(queue_rows) + list(metric_rows):
        article_id = row["article_id"]
        platform = row["platform"]
        if article_id in platform_map and platform and platform not in platform_map[article_id]:
            platform_map[article_id].append(platform)

    for row in rows:
        for platform in infer_article_platforms_from_summary(row.get("summary")):
            if platform not in platform_map[row["id"]]:
                platform_map[row["id"]].append(platform)
    return platform_map


def enrich_article_platforms(conn, articles):
    platform_map = build_platform_map(conn, articles)
    for article in articles:
        platforms = platform_map.get(article.get("id"), [])
        article["platforms"] = platforms
        article["platform_names"] = [article_platform_label(platform) for platform in platforms]
        article["analytics_platform"] = article_analytics_platform(platforms[0]) if platforms else ""
    return articles


# ── 列表分页：状态口径 ────────────────────────────────────────────────────────
# 文章状态优先看平台侧（article_platform_posts），没有平台记录才退回本地 status。
# 这段规则必须和前端 articleStatusKey / platformPostStatusText 保持一致，
# 否则「按状态筛选」筛出来的行和表格里显示的徽标会对不上。
PLATFORM_STATUS_TEXT_RULES = [
    (re.compile(r"^(publish|published|success|online|normal)$", re.I), "已发布"),
    (re.compile(r"^(draft|unpublish)$", re.I), "草稿"),
    (re.compile(r"^(timer|timerpublish|scheduled)$", re.I), "定时待发"),
    (re.compile(r"^(reviewing|auditing|checking|pending)$", re.I), "审核中"),
    (re.compile(r"^(reject|rejected|fail|failed|forbid)$", re.I), "未通过"),
    (re.compile(r"^(delete|deleted|withdraw)$", re.I), "已删除"),
]


def platform_post_status_text(post):
    if post.get("deleted_at"):
        return "已在平台删除"
    if post.get("is_draft"):
        return "草稿"
    raw = str(post.get("platform_status") or "").strip()
    if not raw:
        return "未知"
    for pattern, label in PLATFORM_STATUS_TEXT_RULES:
        if pattern.match(raw):
            return label
    return raw


def article_status_key(posts, local_status):
    """把一篇文章的平台记录归并成一个状态：published / pending / failed / draft。"""
    if posts:
        texts = [platform_post_status_text(p) for p in posts]
        if any(text == "已发布" for text in texts):
            return "published"
        if any(re.search(r"未通过|失败|已删除", text) for text in texts):
            return "failed"
        if any(re.search(r"审核|定时待发", text) for text in texts):
            return "pending"
        return "draft"
    return "published" if local_status == "published" else "draft"


def build_platform_posts_map(conn, article_ids):
    if not article_ids:
        return {}
    placeholders = ",".join(["?"] * len(article_ids))
    rows = conn.execute(
        """
        SELECT article_id, platform, platform_status, is_draft, deleted_at, item_id, url
        FROM article_platform_posts
        WHERE article_id IN (%s)
        ORDER BY id ASC
        """ % placeholders,
        article_ids,
    ).fetchall()
    out = {}
    for row in rows:
        out.setdefault(row["article_id"], []).append(dict(row))
    return out


def article_library_stats(conn):
    """文章总量 / 已发布 / 草稿——给首页概览用，不受列表筛选影响。"""
    total = conn.execute("SELECT COUNT(*) AS n FROM articles").fetchone()["n"] or 0
    published = conn.execute(
        "SELECT COUNT(*) AS n FROM articles WHERE status='published'").fetchone()["n"] or 0
    return {"total": total, "published": published, "draft": max(0, total - published)}


def build_scheduled_map(conn, article_ids):
    """article_id → 定时发布时间（文本）。

    定时发布在队列表里落的是 status='scheduled' + scheduled_at；同一篇多平台共用
    一篇文章会建多条行，时间基本一样，取最早那个。到点翻成 drafted 时
    scheduled_at 会被清空（取消定时也清），所以「有值」就等于「还挂着定时」。
    """
    article_ids = [a for a in article_ids if a]
    if not article_ids:
        return {}
    placeholders = ",".join("?" for _ in article_ids)
    rows = conn.execute(
        """
        SELECT article_id, scheduled_at
        FROM hotspot_publish_queue
        WHERE status='scheduled' AND scheduled_at IS NOT NULL AND scheduled_at!=''
          AND article_id IN (%s)
        """ % placeholders,
        article_ids,
    ).fetchall()
    out = {}
    for row in rows:
        aid = row["article_id"]
        at = str(row["scheduled_at"] or "").strip()
        if not aid or not at:
            continue
        if not out.get(aid) or at < out[aid]:
            out[aid] = at
    return out


def enrich_article_hotspot_source(conn, articles):
    """给文章补上「来源」信息（原「发布历史」那张表独有的四个字段）。

    发布历史卡片已合并进文章管理：hotspot_publish_queue 和 articles 实测是一对一
    （每次队列执行都新建一篇文章，73 条成功记录对应 73 个不重复 article_id），
    所以按 article_id 取一条即可。没有队列记录的文章是手动新建/其他流程产生的，
    前端显示「手动」。
    """
    article_ids = [a.get("id") for a in articles if a.get("id")]
    if not article_ids:
        return articles
    placeholders = ",".join("?" for _ in article_ids)
    rows = conn.execute(
        """
        SELECT q.id AS queue_id, q.article_id, q.target_platform, q.style_key,
               q.risk_level, q.status AS queue_status, q.finished_at,
               h.title AS hotspot_title, h.platform AS hotspot_platform,
               h.heat_score AS hotspot_heat_score
        FROM hotspot_publish_queue q
        LEFT JOIN hotspots h ON q.hotspot_id = h.id
        WHERE q.article_id IN (%s)
        ORDER BY q.id ASC
        """ % placeholders,
        article_ids,
    ).fetchall()
    by_article = {}
    for row in rows:
        item = dict(row)
        item["target_platform_label"] = hotspot_publish_platform_name(item.get("target_platform"))
        item["style_label"] = style_preset_label(item.get("target_platform"), item.get("style_key"))
        by_article[item["article_id"]] = item
    for article in articles:
        article["hotspot_source"] = by_article.get(article.get("id"))
    # 定时发布标志：挂在文章上，列表里标一下 + 悬浮显示几点发
    scheduled = build_scheduled_map(conn, article_ids)
    for article in articles:
        at = scheduled.get(article.get("id"))
        article["scheduled_at"] = at or ""
        article["scheduled_at_text"] = at[:16] if at else ""
    return articles


@app.route("/api/articles", methods=["GET"])
def list_articles():
    """文章列表（服务端分页）。

    以前一次性把全表连同正文甩给前端（259 篇 ≈ 1MB），前端自己 slice 出当前页。
    现在筛选 + 分页都在服务端做：先按条件算出命中的 id 和总数，只把当前页那一
    小段 SELECT * 出来（正文只给这一页），返回的 total 供分页条显示。

    平台 / 状态筛选用的是和列表展示完全相同的口径（build_platform_map +
    article_status_key），所以不会出现「筛得到但显示不对」的情况。
    """
    page = _clamp_int(request.args.get("page"), 1, 1, None)
    page_size = _clamp_int(request.args.get("page_size"), 20, 1, 200)
    platform = str(request.args.get("platform") or "").strip()
    status = str(request.args.get("status") or "").strip()
    keyword = str(request.args.get("keyword") or "").strip()

    with get_db() as conn:
        where, params = [], []
        if keyword:
            where.append("title LIKE ?")
            params.append("%%%s%%" % keyword)
        where_sql = (" WHERE " + " AND ".join(where)) if where else ""

        # 先只取轻量列做筛选，避免把 259 篇正文都读进内存
        candidates = rows_to_list(conn.execute(
            "SELECT id, title, status, summary FROM articles%s ORDER BY created_at DESC" % where_sql,
            params,
        ).fetchall())

        platform_map = build_platform_map(conn, candidates)
        posts_map = build_platform_posts_map(conn, [r["id"] for r in candidates])
        # 定时发布的行没有平台记录，本地 status 还是草稿；筛选时按「定时待发」
        # 归到 pending，和前端 articleStatusKey 的口径保持一致
        scheduled_map = build_scheduled_map(conn, [r["id"] for r in candidates])

        matched_ids = []
        for row in candidates:
            if platform and platform not in platform_map.get(row["id"], []):
                continue
            if status:
                key = article_status_key(posts_map.get(row["id"], []), row.get("status"))
                if key == "draft" and scheduled_map.get(row["id"]):
                    key = "pending"
                if key != status:
                    continue
            matched_ids.append(row["id"])

        total = len(matched_ids)
        total_pages = max(1, (total + page_size - 1) // page_size)
        # 删完当前页最后一篇时前端还停在原页码，这里兜住，不然会显示空列表
        if page > total_pages:
            page = total_pages
        page_ids = matched_ids[(page - 1) * page_size:page * page_size]

        if page_ids:
            placeholders = ",".join(["?"] * len(page_ids))
            rows = conn.execute(
                "SELECT * FROM articles WHERE id IN (%s) ORDER BY created_at DESC" % placeholders,
                page_ids,
            ).fetchall()
            items = rows_to_list(rows)
            enrich_article_platforms(conn, items)
            enrich_article_hotspot_source(conn, items)
        else:
            items = []

        stats = article_library_stats(conn)

    return jsonify({
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "stats": stats,
    })


@app.route("/api/articles/<int:article_id>", methods=["GET"])
def get_article(article_id):
    """单篇详情。列表改成服务端分页后，前端手里只有当前页，
    队列跳转、数据分析反查这类「按 id 找文章」的场景得有个地方单独取。"""
    with get_db() as conn:
        row = conn.execute("SELECT * FROM articles WHERE id=?", (article_id,)).fetchone()
        if not row:
            return jsonify({"detail": "文章不存在"}), 404
        item = row_to_dict(row)
        enrich_article_platforms(conn, [item])
        enrich_article_hotspot_source(conn, [item])
    return jsonify(item)


@app.route("/api/articles", methods=["POST"])
def create_article():
    data = request.get_json()
    title   = (data.get("title") or "").strip()
    content = data.get("content") or ""
    summary = data.get("summary") or ""
    if not title:
        return jsonify({"detail": "标题不能为空"}), 400
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO articles (title, content, summary) VALUES (?,?,?)",
            (title, content, summary)
        )
        conn.commit()
        row = conn.execute("SELECT * FROM articles WHERE id=?", (cur.lastrowid,)).fetchone()
    return jsonify(row_to_dict(row)), 201


@app.route("/api/articles/<int:article_id>", methods=["PUT"])
def update_article(article_id):
    data = request.get_json()
    title   = (data.get("title") or "").strip()
    content = data.get("content") or ""
    summary = data.get("summary") or ""
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_db() as conn:
        conn.execute(
            "UPDATE articles SET title=?, content=?, summary=?, updated_at=? WHERE id=?",
            (title, content, summary, now, article_id)
        )
        conn.commit()
        row = conn.execute("SELECT * FROM articles WHERE id=?", (article_id,)).fetchone()
    if not row:
        return jsonify({"detail": "文章不存在"}), 404
    return jsonify(row_to_dict(row))


@app.route("/api/articles/<int:article_id>", methods=["DELETE"])
def delete_article(article_id):
    with get_db() as conn:
        conn.execute("DELETE FROM articles WHERE id=?", (article_id,))
        conn.commit()
    return jsonify({"ok": True})


# ══════════════════════════════════════════════════════════════════════════════
# 生成稿去重（存量清理）
# ══════════════════════════════════════════════════════════════════════════════
# 背景：同一条新闻会在多个来源榜重复出现（bilibili / bilibili-hot-search 各一条），
# 旧逻辑按 hotspot_id 去重挡不住，同一新闻被写了又写；更早还有一段前端连打发布接口的
# 时期，每次尝试都 INSERT 一篇，失败的尝试全留在库里成了「发布完还有草稿」。
# 入口去重已修（enqueue / 每日流水线挑热点都按标题挡），这里清存量：
#   · 只动「生成稿」（summary 以 热点点评 - / 每日流水线 - 开头），手写草稿一律不碰；
#   · 同标题已发布过 → 该标题下的生成草稿都是重复尝试残留，删；
#   · 同标题全是草稿 → 只留最新一篇；
#   · 同内容被重复发布出的多篇已发布稿 → 按平台分组留最新一篇；
#   · 绑了平台作品（article_platform_posts）或被活跃队列项引用的草稿保留（待发/待重试）。
def dedupe_generated_articles():
    """
    清理重复的生成稿，并取消会造成重复发布的队列项。幂等，可在启动时或手动调用。

    返回值:
        dict，{ok, removed, groups, queue_cancelled}。
    """
    removed = 0
    groups = 0
    cancelled = 0
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_db() as conn:
        # 1) 同标题热点在该平台已发布成功（success），还挂着的活跃队列项再发就是重复，取消
        dup_queue_rows = conn.execute(
            "SELECT q.id FROM hotspot_publish_queue q"
            " JOIN hotspots h ON h.id = q.hotspot_id"
            " WHERE q.status IN ('drafted','queued','stopped')"
            "   AND EXISTS ("
            "     SELECT 1 FROM hotspot_publish_queue q2"
            "     JOIN hotspots h2 ON h2.id = q2.hotspot_id"
            "     WHERE q2.id != q.id AND q2.status = 'success'"
            "       AND q2.target_platform = q.target_platform"
            "       AND TRIM(h2.title) = TRIM(h.title))",
        ).fetchall()
        for r in dup_queue_rows:
            cur = conn.execute(
                "UPDATE hotspot_publish_queue SET status='failed',"
                " error_msg='同标题热点已发布过，自动取消避免重复', finished_at=?"
                " WHERE id=? AND status IN ('drafted','queued','stopped')",
                (now, r["id"]),
            )
            cancelled += cur.rowcount or 0
        # 2) 同标题的重复生成草稿。注意组要按「生成稿全体」聚：
        #    1 篇草稿 + 1 篇已发布 也是重复组（发布完还剩草稿的典型形态），
        #    只数草稿会漏掉这种。
        titles = conn.execute(
            "SELECT TRIM(title) AS t FROM articles"
            " WHERE (summary LIKE '热点点评 - %' OR summary LIKE '每日流水线 - %')"
            " GROUP BY t"
            " HAVING SUM(CASE WHEN status='draft' THEN 1 ELSE 0 END) >= 1"
            "   AND (SUM(CASE WHEN status='draft' THEN 1 ELSE 0 END) > 1"
            "        OR SUM(CASE WHEN status='published' THEN 1 ELSE 0 END) > 0)"
        ).fetchall()
        for g in titles:
            title = g["t"]
            has_published = conn.execute(
                "SELECT 1 FROM articles WHERE TRIM(title)=? AND status='published' LIMIT 1",
                (title,),
            ).fetchone()
            drafts = conn.execute(
                "SELECT a.id FROM articles a"
                " WHERE TRIM(a.title)=? AND a.status='draft'"
                "   AND (a.summary LIKE '热点点评 - %' OR a.summary LIKE '每日流水线 - %')"
                "   AND NOT EXISTS (SELECT 1 FROM article_platform_posts ap WHERE ap.article_id=a.id)"
                "   AND NOT EXISTS (SELECT 1 FROM hotspot_publish_queue q WHERE q.article_id=a.id"
                "                   AND q.status IN ('drafted','queued','running','stopped','drafting'))"
                " ORDER BY a.id DESC",
                (title,),
            ).fetchall()
            # 已发布过 → 全删；全是草稿 → 留最新一篇
            doomed = drafts[1:] if not has_published else drafts
            if not doomed:
                continue
            groups += 1
            for r in doomed:
                conn.execute("DELETE FROM material_asset_links WHERE article_id=?", (r["id"],))
                conn.execute("DELETE FROM publish_tasks WHERE article_id=?", (r["id"],))
                conn.execute("DELETE FROM articles WHERE id=?", (r["id"],))
                removed += 1
        # 3) 同一内容被重复发布出的多篇已发布稿（历史并发连打时期攒下的）：
        #    按标题 + summary 里的目标平台分组，保留最新一篇，老的连同指标一起清。
        #    平台取 summary 第二段（热点点评 - 微头条 - … / 每日流水线 - 百家号 - …）；
        #    发布版 summary 固定 ≥3 个 ' - '（前缀-平台-风格-热点标题），
        #    草稿版只有 2 个，用它排除「热点点评 - weibo - 标题」这种来源平台前缀。
        pub_groups = conn.execute(
            "SELECT TRIM(title) AS t, TRIM(SUBSTR(summary, INSTR(summary, ' - ') + 3,"
            "       INSTR(SUBSTR(summary, INSTR(summary, ' - ') + 3), ' - ') - 1)) AS plat"
            " FROM articles"
            " WHERE status='published' AND (summary LIKE '热点点评 - %' OR summary LIKE '每日流水线 - %')"
            "   AND LENGTH(summary) - LENGTH(REPLACE(summary, ' - ', '')) >= 9"
            " GROUP BY t, plat HAVING COUNT(*) > 1"
        ).fetchall()
        for g in pub_groups:
            rows = conn.execute(
                "SELECT a.id FROM articles a"
                " WHERE TRIM(a.title)=? AND a.status='published'"
                "   AND (a.summary LIKE '热点点评 - ' || ? || ' - %'"
                "        OR a.summary LIKE '每日流水线 - ' || ? || ' - %')"
                "   AND LENGTH(a.summary) - LENGTH(REPLACE(a.summary, ' - ', '')) >= 9"
                "   AND NOT EXISTS (SELECT 1 FROM article_platform_posts ap WHERE ap.article_id=a.id)"
                " ORDER BY a.id DESC",
                (g["t"], g["plat"], g["plat"]),
            ).fetchall()
            doomed = rows[1:]      # 保留最新一篇
            if not doomed:
                continue
            groups += 1
            for r in doomed:
                conn.execute("DELETE FROM article_metrics WHERE article_id=?", (r["id"],))
                conn.execute("DELETE FROM material_asset_links WHERE article_id=?", (r["id"],))
                conn.execute("DELETE FROM publish_tasks WHERE article_id=?", (r["id"],))
                conn.execute("DELETE FROM articles WHERE id=?", (r["id"],))
                removed += 1
        conn.commit()
    if removed or cancelled:
        app_log("info", "articles.dedupe", removed=removed, groups=groups, queue_cancelled=cancelled)
    return {"ok": True, "removed": removed, "groups": groups, "queue_cancelled": cancelled}


@app.route("/api/articles/dedupe", methods=["POST"])
def dedupe_articles_api():
    """手动触发一次生成稿去重（服务启动时也会自动跑一遍）。"""
    result = dedupe_generated_articles()
    return jsonify(result)


# ══════════════════════════════════════════════════════════════════════════════
# 数据分析 API
# ══════════════════════════════════════════════════════════════════════════════


# ══════════════════════════════════════════════════════════════════════════════
# 平台 Cookie：账号管理页点平台 → 下方看账号信息 + 粘 Cookie（供后续爬取）
# ══════════════════════════════════════════════════════════════════════════════
# 存 data/media 的 platform_cookies 表（每平台一行，后粘的覆盖先粘的）。
# 为什么要单独一张表：账号没绑定（accounts 里没这行）的平台也要能先存 Cookie，
# 而登录态判定一直走的是专用 Chrome 的实时 cookie，两者互不干扰。
COOKIE_MAX_LEN = 20000


def platform_cookie_pairs(text):
    """把粘进来的一整串 Cookie 拆成 {name: value}。

    容错处理：带 `Cookie:` 前缀、用换行分隔（DevTools 复制常见）、
    值里带 `=`（base64 / JWT）都按「第一个等号切」处理。
    """
    raw = str(text or "").strip()
    if raw[:7].lower() == "cookie:":
        raw = raw[7:]
    pairs = {}
    for chunk in re.split(r"[;\n\r]+", raw):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        name, value = chunk.split("=", 1)
        name = name.strip()
        if name:
            pairs[name] = value.strip().strip('"')
    return pairs


def platform_cookie_required(platform):
    rule = LOGIN_COOKIE_RULES.get(platform) or ("", ())
    return [n for n in (rule[1] or []) if n]


def platform_cookie_brief(platform, row):
    """给前端的摘要：只回 cookie 名字，不回值（值属于凭据，没必要往返暴露）。"""
    required = platform_cookie_required(platform)
    if not row:
        return {"ok": True, "platform": platform, "has": False, "count": 0,
                "names": [], "length": 0, "updated_at": "", "source": "",
                "required": required, "missing": required, "valid": False}
    pairs = platform_cookie_pairs(row["cookie"])
    names = list(pairs.keys())
    missing = [n for n in required if not pairs.get(n)]
    return {"ok": True, "platform": platform, "has": True, "count": len(names),
            "names": names[:40], "length": len(str(row["cookie"] or "")),
            "updated_at": row["updated_at"] or "", "source": row["source"] or "paste",
            "required": required, "missing": missing, "valid": not missing}


def platform_cookie_check(platform, cookie):
    """保存前的体检结果：缺哪个关键 cookie 直接告诉用户，别等爬的时候才发现没登录。"""
    pairs = platform_cookie_pairs(cookie)
    required = platform_cookie_required(platform)
    missing = [n for n in required if not pairs.get(n)]
    return {"count": len(pairs), "names": list(pairs.keys())[:40],
            "required": required, "missing": missing, "valid": not missing}


def platform_cookie_save(conn, platform, cookie, source="paste"):
    # platform 是主键，直接 upsert：粘第二遍就是覆盖，不用先查再分支
    conn.execute(
        "INSERT INTO platform_cookies (platform, cookie, source, updated_at)"
        " VALUES (?,?,?,datetime('now','localtime'))"
        " ON CONFLICT(platform) DO UPDATE SET cookie=excluded.cookie,"
        " source=excluded.source, updated_at=excluded.updated_at",
        (platform, cookie, source))
    conn.commit()


def platform_cookie_text(platform):
    """给爬虫/同步任务用：取这个平台手动粘贴的那份 Cookie（没有就空串）。

    登录态判定仍然走专用 Chrome 的实时 cookie，这里只是给「不开浏览器也能爬」
    的场景提供一条稳定凭据。
    """
    with get_db() as conn:
        row = conn.execute("SELECT cookie FROM platform_cookies WHERE platform=?",
                           (platform,)).fetchone()
    return str(row["cookie"] or "") if row else ""


@app.route("/api/accounts/cookie", methods=["GET"])
def get_platform_cookie():
    """读某个平台已保存的 Cookie 摘要（不含值）。"""
    platform = (request.args.get("platform") or "").strip()
    if platform not in PLATFORM_NAMES:
        return jsonify({"ok": False, "msg": "未知平台：%s" % platform}), 400
    with get_db() as conn:
        row = conn.execute("SELECT * FROM platform_cookies WHERE platform=?", (platform,)).fetchone()
    return jsonify(platform_cookie_brief(platform, row))


@app.route("/api/accounts/cookie", methods=["POST"])
def save_platform_cookie():
    """保存手动粘贴的 Cookie。

    小红书额外写回 Spider_XHS/.env（COOKIES=...），这样「小红书收藏」
    那几个模块立刻就能用这份 Cookie 去爬，不用等扫码登录。
    """
    data = request.get_json(silent=True) or {}
    platform = str(data.get("platform") or "").strip()
    cookie = str(data.get("cookie") or "").strip()
    if platform not in PLATFORM_NAMES:
        return jsonify({"ok": False, "msg": "未知平台：%s" % platform}), 400
    if not cookie:
        return jsonify({"ok": False, "msg": "Cookie 不能为空"}), 400
    if len(cookie) > COOKIE_MAX_LEN:
        return jsonify({"ok": False, "msg": "Cookie 太长（%d 字符），确认没粘错内容？" % len(cookie)}), 400
    check = platform_cookie_check(platform, cookie)
    if not check["count"]:
        return jsonify({"ok": False, "msg": "没解析出任何 name=value，检查一下格式（应形如 a=1; b=2）"}), 400
    with get_db() as conn:
        platform_cookie_save(conn, platform, cookie, "paste")
        row = conn.execute("SELECT * FROM platform_cookies WHERE platform=?", (platform,)).fetchone()
    if platform == "xiaohongshu":
        try:
            _write_xhs_cookie(cookie)
        except Exception as exc:                       # noqa: BLE001
            app_log("warn", "cookie.xhs_env_write_failed", error=str(exc)[:200])
    app_log("info", "cookie.saved", platform=platform, count=check["count"],
            missing=check["missing"])
    brief = platform_cookie_brief(platform, row)
    if check["missing"]:
        brief["msg"] = "已保存 %d 项，但缺少关键 Cookie（%s），爬取可能仍判未登录" % (
            check["count"], "、".join(check["missing"]))
    else:
        brief["msg"] = "已保存 %d 项 Cookie，可用于后续爬取" % check["count"]
    return jsonify(brief)


@app.route("/api/accounts/cookie", methods=["DELETE"])
def clear_platform_cookie():
    platform = (request.args.get("platform") or "").strip()
    if platform not in PLATFORM_NAMES:
        return jsonify({"ok": False, "msg": "未知平台：%s" % platform}), 400
    with get_db() as conn:
        conn.execute("DELETE FROM platform_cookies WHERE platform=?", (platform,))
        conn.commit()
    if platform == "xiaohongshu":
        try:
            _write_xhs_cookie("")                      # 顺手清掉 .env，免得爬虫继续用旧凭据
        except Exception:
            pass
    app_log("info", "cookie.cleared", platform=platform)
    return jsonify({"ok": True, "platform": platform, "has": False, "msg": "已清除该平台 Cookie"})


@app.route("/api/accounts/cookie/live", methods=["GET"])
def get_platform_cookie_live():
    """从专用 Chrome 现读一份该平台的 Cookie 串，给「读取浏览器 Cookie」按钮用。

    Chrome 没开 / 没有该平台页面时返回 ok=false，前端提示「先打开首页或扫码登录」。
    """
    platform = (request.args.get("platform") or "").strip()
    if platform not in LOGIN_COOKIE_RULES:
        return jsonify({"ok": False, "msg": "该平台还没有登录 cookie 规则，只能手动粘"}), 400
    try:
        got = _lc_cookies(platform) or {}
    except Exception as exc:                           # noqa: BLE001
        return jsonify({"ok": False, "msg": "读取浏览器 Cookie 失败：%s" % str(exc)[:150]}), 500
    if not got:
        return jsonify({"ok": False,
                        "msg": "没读到（专用 Chrome 没开，或还没有该平台的标签页）——先点「打开首页」再试"})
    cookie = "; ".join("%s=%s" % (n, (c or {}).get("value") or "") for n, c in got.items())
    return jsonify({"ok": True, "platform": platform, "cookie": cookie, "count": len(got)})


# ══════════════════════════════════════════════════════════════════════════════
# Cookie 实测：拿这段 Cookie 真去打一次平台只读接口，看是不是**真的还登录着**
# ══════════════════════════════════════════════════════════════════════════════
# 「关键项齐全」只能证明 name=value 里有 web_session 这种名字，证明不了它没过期
# （web_session / slave_sid 都是几周就掉的东西）。所以这里不看名字看结果：
# 请求平台自己的「我是谁」接口，它认这段 Cookie 才算可用。
#
# 约束：
#   · 只发 GET，只读接口，绝不产生任何写操作（点测试不会发文、不会改资料）；
#   · Cookie 值不进日志、不回显给前端，日志只记平台 + 结论；
#   · 判不出来（接口改版 / 网络不通）一律回 valid=None + 原因，绝不猜成「有效」。
COOKIE_PROBE_TIMEOUT = 12
COOKIE_PROBE_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def _cookie_probe_get(url, cookie, referer="", follow=False):
    """发一次 GET，返回 (status, final_url, body, headers)。

    异常不往外抛：连不上就 status=0 + body 里写原因，让上层统一展示。
    明确关掉代理——本机注入了 HTTP_PROXY，平台接口走代理常被劫持成 502。
    """
    import requests
    headers = {"User-Agent": COOKIE_PROBE_UA,
               "Accept-Language": "zh-CN,zh;q=0.9",
               "Accept": "text/html,application/json;q=0.9,*/*;q=0.8"}
    if cookie:
        headers["Cookie"] = cookie
    if referer:
        headers["Referer"] = referer
    try:
        resp = requests.get(url, headers=headers, timeout=COOKIE_PROBE_TIMEOUT,
                            allow_redirects=follow, proxies={"http": "", "https": ""})
        return resp.status_code, resp.url, (resp.text or ""), resp.headers
    except Exception as exc:                           # noqa: BLE001
        return 0, url, "NETWORK_ERROR: %s" % str(exc)[:160], {}


def _probe_json_field(body, anchor, field, span=2500):
    """在 body 里 anchor 之后 span 字符内取一个 JSON 字符串字段（平台页面里的内嵌状态用）。"""
    i = body.find(anchor)
    if i < 0:
        return ""
    m = re.search(r'"%s"\s*:\s*"([^"]{0,80})"' % re.escape(field), body[i:i + span])
    return m.group(1) if m else ""


def _probe_deep_pick(data, keys, depth=0):
    """从平台返回的 JSON 里递归找第一个命中的字段（各平台 user_info 结构不统一）。"""
    if depth > 6:
        return ""
    if isinstance(data, dict):
        for k in keys:
            v = data.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
        for v in data.values():
            got = _probe_deep_pick(v, keys, depth + 1)
            if got:
                return got
    elif isinstance(data, list):
        for v in data[:5]:
            got = _probe_deep_pick(v, keys, depth + 1)
            if got:
                return got
    return ""


def _probe_net_error(body):
    return {"valid": None, "msg": "连不上平台：%s" % str(body or "")[:120].replace("NETWORK_ERROR: ", "")}


# ── 各平台探针 ──────────────────────────────────────────────────────────────
# 每个探针返回 {"valid": True/False/None, "who": 昵称可选, "msg": 一句人话}

def _probe_xiaohongshu(cookie):
    # 探索页 HTML 里内嵌 __INITIAL_STATE__，user.loggedIn 是它自己的登录判定；
    # 带 Cookie 拿到 loggedIn=true 时同一段里还有 userInfo.nickname。
    status, _url, body, _h = _cookie_probe_get(
        "https://www.xiaohongshu.com/explore", cookie, "https://www.xiaohongshu.com/")
    if not status:
        return _probe_net_error(body)
    m = re.search(r'"loggedIn"\s*:\s*(true|false)', body)
    if not m:
        return {"valid": None,
                "msg": "拿到页面（HTTP %s）但没找到登录标记，小红书可能改版了" % status}
    if m.group(1) == "false":
        return {"valid": False, "msg": "小红书判定未登录（loggedIn=false），这段 Cookie 已失效"}
    return {"valid": True,
            "who": _probe_json_field(body, '"userInfo"', "nickname"),
            "msg": "小红书判定已登录（loggedIn=true）"}


def _probe_weixin(cookie):
    # 有效 Cookie 请求后台根路径会被 302 到 /cgi-bin/home?...&token=xxx；
    # 没登录则直接 200 回扫码登录页（页面里有 login_frame）。
    status, final, body, headers = _cookie_probe_get("https://mp.weixin.qq.com/", cookie)
    if not status:
        return _probe_net_error(body)
    loc = ""
    for k, v in (headers or {}).items():
        if str(k).lower() == "location":
            loc = str(v or "")
            break
    if status in (301, 302, 303, 307, 308):
        low = loc.lower()
        if "token=" in loc:
            return {"valid": True, "msg": "公众号后台已跳进登录态页面（Location 带 token）"}
        if "login" in low or "passport" in low:
            return {"valid": False, "msg": "公众号后台把请求踢回了登录页，这段 Cookie 已失效"}
        return {"valid": None, "msg": "公众号跳转到了 %s，判不出来" % (loc[:80] or "未知地址")}
    if "login_frame" in body:
        return {"valid": False, "msg": "公众号返回的是扫码登录页，这段 Cookie 已失效"}
    if "commonData" in body:
        return {"valid": True, "who": _probe_json_field(body, '"commonData"', "nick_name"),
                "msg": "公众号后台返回了登录态页面（无 login_frame）"}
    return {"valid": None, "msg": "公众号页面结构没认出来（HTTP %s），可能改版了" % status}


def _probe_toutiao(cookie):
    # 创作者中心的账号接口：未登录固定回 {"code":100004,"message":"user not login"}。
    status, _url, body, _h = _cookie_probe_get(
        "https://mp.toutiao.com/mp/agw/creator_center/user_info?app_id=1231", cookie,
        "https://mp.toutiao.com/profile_v4/index")
    if not status:
        return _probe_net_error(body)
    try:
        data = json.loads(body)
    except Exception:                                  # noqa: BLE001
        return {"valid": None, "msg": "头条接口没回 JSON（HTTP %s），可能改版了" % status}
    code = data.get("code", data.get("err_no"))
    if str(code) == "0":
        return {"valid": True,
                "who": _probe_deep_pick(data, ("name", "nickname", "screen_name",
                                              "media_name", "user_name")),
                "msg": "头条账号接口确认登录态"}
    msg = str(data.get("message") or data.get("reason") or "")[:80]
    if str(code) == "100004" or "not login" in msg.lower():
        return {"valid": False, "msg": "头条接口回「user not login」，这段 Cookie 已失效"}
    return {"valid": None, "msg": "头条接口回 code=%s %s，判不出来" % (code, msg)}


def _probe_bilibili(cookie):
    status, _url, body, _h = _cookie_probe_get(
        "https://api.bilibili.com/x/web-interface/nav", cookie, "https://www.bilibili.com/")
    if not status:
        return _probe_net_error(body)
    try:
        data = json.loads(body)
    except Exception:                                  # noqa: BLE001
        return {"valid": None, "msg": "B站接口没回 JSON（HTTP %s）" % status}
    d = data.get("data") or {}
    if d.get("isLogin"):
        return {"valid": True, "who": str(d.get("uname") or ""),
                "msg": "B站 nav 接口确认登录态"}
    return {"valid": False, "msg": "B站接口回「%s」，这段 Cookie 已失效"
                                   % (data.get("message") or "未登录")}


def _probe_zhihu(cookie):
    status, _url, body, _h = _cookie_probe_get(
        "https://www.zhihu.com/api/v4/me", cookie, "https://www.zhihu.com/")
    if not status:
        return _probe_net_error(body)
    if status in (401, 403):
        return {"valid": False, "msg": "知乎 /api/v4/me 回 %s，这段 Cookie 已失效" % status}
    try:
        data = json.loads(body)
    except Exception:                                  # noqa: BLE001
        return {"valid": None, "msg": "知乎接口没回 JSON（HTTP %s）" % status}
    name = str(data.get("name") or "").strip()
    if status == 200 and name:
        return {"valid": True, "who": name, "msg": "知乎 /api/v4/me 确认登录态"}
    return {"valid": None, "msg": "知乎接口有响应（HTTP %s）但没取到账号名" % status}


def _probe_baijiahao(cookie):
    # 没登录时 /builder/rc/home 会 302 到 /builder/theme/bjh/login；能直接拿到 200 就是登录态。
    status, final, body, headers = _cookie_probe_get(
        "https://baijiahao.baidu.com/builder/rc/home", cookie, "https://baijiahao.baidu.com/")
    if not status:
        return _probe_net_error(body)
    target = (final or "").lower()
    if status in (301, 302, 303, 307, 308) or "login" in target or "passport" in target:
        return {"valid": False, "msg": "百家号后台跳到了登录页，这段 Cookie 已失效"}
    if status == 200:
        return {"valid": True, "msg": "百家号后台直接返回了 200（没被踢去登录页）"}
    return {"valid": None, "msg": "百家号回了 HTTP %s，判不出来" % status}


COOKIE_PROBE_FUNCS = {
    "xiaohongshu": _probe_xiaohongshu,
    "weixin":      _probe_weixin,
    "toutiao":     _probe_toutiao,
    "toutiao_micro": _probe_toutiao,
    "bilibili":    _probe_bilibili,
    "zhihu":       _probe_zhihu,
    "baijiahao":   _probe_baijiahao,
}


@app.route("/api/accounts/cookie/test", methods=["POST"])
def test_platform_cookie():
    """实测一段 Cookie 还能不能登录。

    传了 cookie 就测传的（还没保存的草稿），没传就测已保存的那份。
    返回 valid: True 有效 / False 已失效 / None 判不出来（附原因）。
    """
    data = request.get_json(silent=True) or {}
    platform = str(data.get("platform") or "").strip()
    if platform not in PLATFORM_NAMES:
        return jsonify({"ok": False, "msg": "未知平台：%s" % platform}), 400
    cookie = str(data.get("cookie") or "").strip()
    source = "draft"
    if not cookie:
        cookie = platform_cookie_text(platform).strip()
        source = "saved"
    if not cookie:
        return jsonify({"ok": False, "msg": "还没有 Cookie 可测：先粘一段，或先保存"}), 400
    probe = COOKIE_PROBE_FUNCS.get(platform)
    if not probe:
        return jsonify({"ok": True, "supported": False, "valid": None,
                        "platform": platform, "source": source,
                        "msg": "该平台还没做自动验证（只知道关键项齐不齐），真发一篇最准"})
    t0 = time.time()
    try:
        res = probe(cookie) or {}
    except Exception as exc:                           # noqa: BLE001
        app_log("warn", "cookie.test_failed", platform=platform, error=str(exc)[:200])
        return jsonify({"ok": False, "msg": "测试失败：%s" % str(exc)[:160]}), 500
    ms = int((time.time() - t0) * 1000)
    out = {"ok": True, "supported": True, "platform": platform, "source": source,
           "valid": res.get("valid"), "who": res.get("who") or "",
           "msg": res.get("msg") or "", "ms": ms,
           "checked_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    # 日志只记结论，不记 Cookie 值
    app_log("info", "cookie.test", platform=platform, source=source,
            valid=out["valid"], ms=ms)
    return jsonify(out)
