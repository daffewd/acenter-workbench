# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.

import datetime
import json
import os
import time

# ── 数据库 ──────────────────────────────────────────────────────────────────
# 连接只创建、不关闭。pysqlite3 的 close 不释放 GIL，而 sqlite3_close 关 WAL 时
# 要拿 sqlite 的文件/inode 锁；另一线程若正持有 WAL 读锁并等待 GIL，两边互等就会
# 把整个进程锁死（2026-10-29 8898 卡死 19 分钟即此：一条线程停在
# pysqlite_connection_close→sqlite3WalClose→unixLock，其余全部卡在 take_gil）。
# 所以改成「取出连接 → 提交/回滚 → 放回池子复用」，进程存活期间永不 close。
_DB_POOL_LOCK = threading.Lock()
_DB_IDLE_CONNS = []


def _new_db_conn():
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


class _DbSession(object):
    """with 块内独占一条连接；退出时提交/回滚并归还，不 close。"""

    __slots__ = ("conn",)

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.conn.commit()
            else:
                self.conn.rollback()
        finally:
            with _DB_POOL_LOCK:
                _DB_IDLE_CONNS.append(self.conn)
        return False


def get_db():
    with _DB_POOL_LOCK:
        conn = _DB_IDLE_CONNS.pop() if _DB_IDLE_CONNS else None
    return _DbSession(conn or _new_db_conn())


def init_db():
    with get_db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS accounts (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            platform        TEXT NOT NULL,
            nickname        TEXT,               -- 备注/用途
            username        TEXT NOT NULL,
            status          TEXT DEFAULT 'active',   -- active|observing|limited|banned
            account_type    TEXT DEFAULT 'alt',      -- main=主号 | alt=小号
            cookie_json     TEXT,
            last_login      TEXT,
            email           TEXT,               -- 绑定邮箱
            two_factor      TEXT,               -- 辅助手机 / 2FA 密钥
            fingerprint_env TEXT,               -- 指纹浏览器环境 ID
            proxy_ip        TEXT,               -- 绑定的代理 IP
            registered_at   TEXT,               -- 平台侧注册日期（YYYY-MM-DD），用于算号龄
            created_at      TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(platform, username)
        );
        CREATE TABLE IF NOT EXISTS account_scrape_usage (
            account_id  INTEGER NOT NULL,
            platform    TEXT NOT NULL,
            day         TEXT NOT NULL,
            posts       INTEGER DEFAULT 0,
            updated_at  TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(account_id, platform, day)
        );
        CREATE TABLE IF NOT EXISTS scrape_tasks (
            task_id        TEXT PRIMARY KEY,
            source         TEXT DEFAULT 'ui',
            client_ref     TEXT,
            platform       TEXT NOT NULL,
            keyword        TEXT,
            target_count   INTEGER DEFAULT 0,
            risk_level     TEXT,
            content_filter TEXT,
            browser_mode   TEXT,
            options_json   TEXT,
            status         TEXT NOT NULL,
            stage          TEXT,
            stage_label    TEXT,
            percent        INTEGER DEFAULT 0,
            message        TEXT,
            error          TEXT,
            queue_position INTEGER,
            quota_clamped  INTEGER DEFAULT 0,
            actual_count   INTEGER DEFAULT 0,
            shortfall      INTEGER,
            result_bytes   INTEGER DEFAULT 0,
            callback_url   TEXT,
            callback_state TEXT DEFAULT 'none',
            schedule_id    TEXT,
            created_at     REAL,
            started_at     REAL,
            finished_at    REAL,
            updated_at     REAL
        );
        CREATE INDEX IF NOT EXISTS idx_scrape_tasks_status ON scrape_tasks(status, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_scrape_tasks_created ON scrape_tasks(created_at DESC);

        CREATE TABLE IF NOT EXISTS scrape_schedules (
            schedule_id  TEXT PRIMARY KEY,
            name         TEXT,
            platform     TEXT NOT NULL,
            keyword      TEXT,
            target_count INTEGER DEFAULT 10,
            risk_level   TEXT DEFAULT 'balanced',
            content_filter TEXT DEFAULT 'all',
            run_at       TEXT,
            enabled      INTEGER DEFAULT 1,
            last_run_at  REAL,
            next_run_at  REAL,
            created_at   REAL
        );

        CREATE TABLE IF NOT EXISTS discovery_history (
            job_id       TEXT PRIMARY KEY,
            platform     TEXT NOT NULL,
            platform_name TEXT,
            keyword      TEXT,
            target_count INTEGER DEFAULT 0,
            actual_count INTEGER DEFAULT 0,
            status       TEXT,
            error        TEXT,
            created_at   REAL,
            finished_at  REAL,
            payload_json TEXT,
            saved_at     TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE INDEX IF NOT EXISTS idx_discovery_history_created
            ON discovery_history(created_at DESC);
        CREATE TABLE IF NOT EXISTS account_events (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id  INTEGER NOT NULL,
            kind        TEXT NOT NULL,
            text        TEXT NOT NULL,
            created_at  TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS articles (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            title       TEXT NOT NULL,
            content     TEXT,
            summary     TEXT,
            status      TEXT DEFAULT 'draft',
            created_at  TEXT DEFAULT (datetime('now','localtime')),
            updated_at  TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS publish_tasks (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            article_id     INTEGER NOT NULL,
            account_id     INTEGER NOT NULL,
            scheduled_time TEXT,
            actual_time    TEXT,
            status         TEXT DEFAULT 'pending',
            result_url     TEXT,
            error_msg      TEXT,
            retry_count    INTEGER DEFAULT 0,
            risk_level     TEXT DEFAULT 'balanced',
            created_at     TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS hotspots (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            title       TEXT NOT NULL,
            platform    TEXT NOT NULL,
            heat_score  INTEGER,
            url         TEXT,
            fetched_at  TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS post_favorites (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            post_url     TEXT UNIQUE,
            platform     TEXT,
            title        TEXT,
            author       TEXT,
            payload_json TEXT,
            created_at   REAL
        );
        CREATE INDEX IF NOT EXISTS idx_post_favorites_created
            ON post_favorites(created_at DESC);
        CREATE TABLE IF NOT EXISTS app_settings (
            key        TEXT PRIMARY KEY,
            value      TEXT NOT NULL,
            updated_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS hotspot_publish_queue (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            hotspot_id     INTEGER NOT NULL,
            target_platform TEXT NOT NULL DEFAULT 'baijiahao',
            style_key       TEXT,
            risk_level     TEXT DEFAULT 'balanced',
            status         TEXT DEFAULT 'queued',
            article_id     INTEGER,
            result_json    TEXT,
            error_msg      TEXT,
            started_at     TEXT,
            finished_at    TEXT,
            created_at     TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS article_metrics (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            metric_key       TEXT UNIQUE,
            article_id       INTEGER,
            account_id       INTEGER,
            platform         TEXT NOT NULL,
            metric_date      TEXT NOT NULL,
            title            TEXT,
            source_url       TEXT,
            impressions      INTEGER DEFAULT 0,
            reads            INTEGER DEFAULT 0,
            likes            INTEGER DEFAULT 0,
            comments         INTEGER DEFAULT 0,
            shares           INTEGER DEFAULT 0,
            followers        INTEGER DEFAULT 0,
            followers_delta  INTEGER DEFAULT 0,
            ctr              REAL DEFAULT 0,
            interaction_rate REAL DEFAULT 0,
            follower_rate    REAL DEFAULT 0,
            raw_json         TEXT,
            created_at       TEXT DEFAULT (datetime('now','localtime')),
            updated_at       TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS analytics_snapshots (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            platform    TEXT NOT NULL,
            account_id  INTEGER,
            source_url  TEXT,
            page_title  TEXT,
            raw_text    TEXT,
            raw_json    TEXT,
            created_at  TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS material_assets (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            title           TEXT,
            kind            TEXT DEFAULT 'image',
            source_type     TEXT DEFAULT 'url',
            source_url      TEXT,
            page_url        TEXT,
            local_path      TEXT,
            public_url      TEXT,
            mime_type       TEXT,
            width           INTEGER,
            height          INTEGER,
            file_size       INTEGER,
            tags            TEXT,
            description     TEXT,
            status          TEXT DEFAULT 'ready',
            error_msg       TEXT,
            raw_json        TEXT,
            created_at      TEXT DEFAULT (datetime('now','localtime')),
            updated_at      TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS material_asset_links (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            asset_id    INTEGER NOT NULL,
            article_id  INTEGER,
            task_id     INTEGER,
            queue_id    INTEGER,
            role        TEXT DEFAULT 'body',
            sort_order  INTEGER DEFAULT 0,
            created_at  TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(asset_id, article_id, task_id, queue_id, role)
        );
        CREATE TABLE IF NOT EXISTS reddit_growth_profiles (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id          INTEGER UNIQUE,
            username            TEXT,
            karma               INTEGER,
            post_karma          INTEGER,
            comment_karma       INTEGER,
            account_age_days    INTEGER,
            activity_score      INTEGER DEFAULT 0,
            risk_level          TEXT DEFAULT 'unknown',
            removed_count       INTEGER DEFAULT 0,
            raw_json            TEXT,
            sync_error          TEXT,
            updated_at          TEXT DEFAULT (datetime('now','localtime')),
            created_at          TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS reddit_growth_plans (
            id                      INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id              INTEGER UNIQUE,
            mode                    TEXT DEFAULT 'balanced',
            model                   TEXT DEFAULT 'GLM-4-Flash',
            topic                   TEXT DEFAULT '',
            comment_style           TEXT DEFAULT '',
            target_communities_json TEXT DEFAULT '[]',
            daily_post_limit        INTEGER DEFAULT 1,
            daily_comment_limit     INTEGER DEFAULT 5,
            daily_like_limit        INTEGER DEFAULT 10,
            min_interval_minutes    INTEGER DEFAULT 6,
            max_interval_minutes    INTEGER DEFAULT 18,
            updated_at              TEXT DEFAULT (datetime('now','localtime')),
            created_at              TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS reddit_growth_tasks (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id    INTEGER,
            type          TEXT NOT NULL,
            community     TEXT,
            target_url    TEXT,
            target_title  TEXT,
            draft_text    TEXT,
            status        TEXT DEFAULT 'queued',
            status_tone   TEXT DEFAULT '',
            result_json   TEXT,
            error_msg     TEXT,
            created_at    TEXT DEFAULT (datetime('now','localtime')),
            updated_at    TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS reddit_growth_actions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id  INTEGER,
            task_id     INTEGER,
            action_type TEXT NOT NULL,
            status      TEXT NOT NULL,
            detail_json TEXT,
            created_at  TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE INDEX IF NOT EXISTS idx_article_metrics_platform_date
            ON article_metrics(platform, metric_date);
        CREATE INDEX IF NOT EXISTS idx_article_metrics_article
            ON article_metrics(article_id, metric_date);
        CREATE INDEX IF NOT EXISTS idx_article_metrics_account
            ON article_metrics(account_id, metric_date);
        CREATE INDEX IF NOT EXISTS idx_analytics_snapshots_platform
            ON analytics_snapshots(platform, created_at);
        CREATE INDEX IF NOT EXISTS idx_material_assets_status
            ON material_assets(status, created_at);
        CREATE INDEX IF NOT EXISTS idx_material_assets_kind
            ON material_assets(kind, created_at);
        CREATE INDEX IF NOT EXISTS idx_material_links_article
            ON material_asset_links(article_id, role, sort_order);
        CREATE INDEX IF NOT EXISTS idx_material_links_task
            ON material_asset_links(task_id, role, sort_order);
        CREATE INDEX IF NOT EXISTS idx_material_links_queue
            ON material_asset_links(queue_id, role, sort_order);
        CREATE INDEX IF NOT EXISTS idx_reddit_growth_tasks_account_status
            ON reddit_growth_tasks(account_id, status, created_at);
        CREATE INDEX IF NOT EXISTS idx_reddit_growth_actions_account_date
            ON reddit_growth_actions(account_id, created_at);
        """)
        # 社区搜索留痕：关键词 → 社区列表，每次查询一行（只保留最近 200 条）
        conn.execute("""
            CREATE TABLE IF NOT EXISTS community_search_log (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                query       TEXT NOT NULL,
                limit_n     INTEGER DEFAULT 0,
                count       INTEGER DEFAULT 0,
                cached      INTEGER DEFAULT 0,
                ok          INTEGER DEFAULT 1,
                error       TEXT,
                items_json  TEXT,
                client_ip   TEXT,
                created_at  REAL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_community_search_log_created"
                     " ON community_search_log(created_at DESC)")
        existing_history_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(discovery_history)").fetchall()
        }
        if "community" not in existing_history_cols:
            conn.execute("ALTER TABLE discovery_history ADD COLUMN community TEXT DEFAULT ''")
        if "community_search" not in existing_history_cols:
            conn.execute("ALTER TABLE discovery_history ADD COLUMN community_search INTEGER DEFAULT 0")
        # 老记录从任务参数里补社区名，列表里才分得清「社区热帖」和「社区内搜索」
        try:
            conn.execute(
                "UPDATE discovery_history SET community = COALESCE(("
                " SELECT json_extract(s.options_json, '$.community') FROM scrape_tasks s"
                " WHERE s.task_id = discovery_history.job_id), '')"
                " WHERE COALESCE(community, '') = ''"
            )
            conn.execute(
                "UPDATE discovery_history SET community_search = CASE WHEN COALESCE(community,'')<>''"
                " AND COALESCE(keyword,'')<>'' THEN 1 ELSE 0 END"
            )
        except Exception:
            pass
        existing_queue_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(hotspot_publish_queue)").fetchall()
        }
        if "style_key" not in existing_queue_cols:
            conn.execute("ALTER TABLE hotspot_publish_queue ADD COLUMN style_key TEXT")
        existing_material_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(material_assets)").fetchall()
        }
        for col_name, col_sql in [
            ("page_url", "TEXT"),
            ("width", "INTEGER"),
            ("height", "INTEGER"),
            ("raw_json", "TEXT"),
        ]:
            if col_name not in existing_material_cols:
                conn.execute("ALTER TABLE material_assets ADD COLUMN %s %s" % (col_name, col_sql))
        # 账号管理台新增列（老库平滑升级）
        existing_account_cols = {r[1] for r in conn.execute("PRAGMA table_info(accounts)")}
        for col_name, col_sql in [
            ("email", "TEXT"),
            ("two_factor", "TEXT"),
            ("fingerprint_env", "TEXT"),
            ("proxy_ip", "TEXT"),
            ("registered_at", "TEXT"),
            ("account_type", "TEXT DEFAULT 'alt'"),
        ]:
            if col_name not in existing_account_cols:
                conn.execute("ALTER TABLE accounts ADD COLUMN %s %s" % (col_name, col_sql))
        conn.commit()
    print("[OK] 数据库初始化完成:", DB_PATH)


# ── 抓取配额（按 账号 × 平台 × 自然日）─────────────────────────────────────
# 号龄越短，每天允许抓的条数越少；没有绑定账号（default 环境）时用兜底额度
DAILY_SCRAPE_LIMITS = {
    "danger": int(os.environ.get("SCRAPE_LIMIT_DANGER", "30")),    # 0~3 天
    "warming": int(os.environ.get("SCRAPE_LIMIT_WARMING", "100")),  # 4~7 天
    "safe": int(os.environ.get("SCRAPE_LIMIT_SAFE", "300")),        # >7 天
    "unbound": int(os.environ.get("SCRAPE_LIMIT_UNBOUND", "300")),  # 没绑定账号
}
SCRAPE_STAGE_LABELS = {
    "danger": "极高危期(0~3天)",
    "warming": "敏感养号期(4~7天)",
    "safe": "相对安全期(>7天)",
    "unbound": "未绑定账号",
}


def _profile_account_id(profile_key):
    key = str(profile_key or "")
    if not key.startswith("acct-"):
        return None
    try:
        return int(key.split("-", 1)[1])
    except (TypeError, ValueError):
        return None


def scrape_quota_snapshot(account_id, platform):
    """算某账号某平台今天的抓取额度：上限按号龄分档，已用记在 account_scrape_usage。"""
    today = datetime.date.today().isoformat()
    limit = DAILY_SCRAPE_LIMITS["unbound"]
    stage = "unbound"
    age_days = None
    if account_id:
        with get_db() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
        if row:
            raw = str(row["registered_at"] or row["created_at"] or "")[:10]
            try:
                day = datetime.datetime.strptime(raw, "%Y-%m-%d").date()
                age_days = max(0, (datetime.date.today() - day).days)
            except ValueError:
                age_days = None
            if age_days is None:
                stage = "safe"
            elif age_days < 4:
                stage = "danger"
            elif age_days <= 7:
                stage = "warming"
            else:
                stage = "safe"
            limit = DAILY_SCRAPE_LIMITS[stage]
    used = 0
    with get_db() as conn:
        used_row = conn.execute(
            "SELECT posts FROM account_scrape_usage WHERE account_id=? AND platform=? AND day=?",
            (account_id or 0, platform, today),
        ).fetchone()
    if used_row:
        used = int(used_row["posts"] or 0)
    return {
        "account_id": account_id,
        "platform": platform,
        "day": today,
        "stage": stage,
        "stage_label": SCRAPE_STAGE_LABELS.get(stage, stage),
        "age_days": age_days,
        "limit": limit,
        "used": used,
        "remaining": max(0, limit - used),
    }


def record_scrape_usage(account_id, platform, posts):
    """累加当天已抓条数。"""
    try:
        posts = int(posts or 0)
    except (TypeError, ValueError):
        posts = 0
    if not account_id or posts <= 0:
        return 0
    today = datetime.date.today().isoformat()
    with get_db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO account_scrape_usage (account_id, platform, day, posts)"
            " VALUES (?, ?, ?, 0)",
            (account_id, platform, today),
        )
        conn.execute(
            "UPDATE account_scrape_usage SET posts = posts + ?,"
            " updated_at = datetime('now','localtime')"
            " WHERE account_id=? AND platform=? AND day=?",
            (posts, account_id, platform, today),
        )
        conn.commit()
    return posts


# ── 工具 ────────────────────────────────────────────────────────────────────
PLATFORM_NAMES = {
    "xiaohongshu": "小红书",
    "toutiao":     "今日头条",
    "zhihu":       "知乎",
    "bilibili":    "B站",
    "baijiahao":   "百家号",
    "weixin":      "微信公众号",
    "penguin":     "企鹅号",
    "wangyi":      "网易号",
    "dayu":        "大鱼号",
    "youtube":     "YouTube",
    "x":           "X",
    "instagram":   "Instagram",
    "tiktok":      "TikTok",
    "facebook":    "Facebook",
    "linkedin":    "LinkedIn",
    "medium":      "Medium",
    "reddit":      "Reddit",
    "threads":     "Threads",
    "weixin_video": "微信视频号",
    "product_hunt": "Product Hunt",
    "douyin":      "抖音",
    "weibo":       "微博",
    "douban":      "豆瓣",
}

PLATFORM_GROUPS = {
    "xiaohongshu": "domestic",
    "toutiao": "domestic",
    "toutiao_micro": "domestic",
    "zhihu": "domestic",
    "bilibili": "domestic",
    "baijiahao": "domestic",
    "weixin": "domestic",
    "weixin_video": "domestic",
    "douyin": "domestic",
    "weibo": "domestic",
    "douban": "domestic",
    "penguin": "domestic",
    "wangyi": "domestic",
    "dayu": "domestic",
    "youtube": "overseas",
    "x": "overseas",
    "instagram": "overseas",
    "tiktok": "overseas",
    "facebook": "overseas",
    "linkedin": "overseas",
    "medium": "overseas",
    "reddit": "overseas",
    "threads": "overseas",
    "product_hunt": "overseas",
}

PLATFORM_GROUP_LABELS = {
    "domestic": "国内平台",
    "overseas": "海外平台",
}

PLATFORM_LOGIN_URLS = {
    "xiaohongshu": "https://www.xiaohongshu.com/explore",
    "toutiao":     "https://mp.toutiao.com/auth/page/login",
    "zhihu":       "https://www.zhihu.com/signin",
    "douyin":      "https://www.douyin.com/",
    "weibo":       "https://weibo.com/login.php",
    "douban":      "https://accounts.douban.com/passport/login",
    "bilibili":    "https://passport.bilibili.com/login",
    "baijiahao":   "https://baijiahao.baidu.com/",
    "weixin":      "https://mp.weixin.qq.com/",
    "penguin":     "https://om.qq.com/userAuth/index",
    "wangyi":      "https://mp.163.com/login.html",
    "dayu":        "https://mp.dayu.com/",
    "youtube":     "https://studio.youtube.com/",
    "x":           "https://x.com/i/flow/login",
    "instagram":   "https://www.instagram.com/accounts/login/",
    "tiktok":      "https://www.tiktok.com/login",
    "facebook":    "https://www.facebook.com/login/",
    "linkedin":    "https://www.linkedin.com/login",
    "medium":      "https://medium.com/m/signin",
    "reddit":      "https://www.reddit.com/login/",
    "threads":     "https://www.threads.net/login",
    "weixin_video": "https://channels.weixin.qq.com/platform",
    "product_hunt": "https://www.producthunt.com/",
}

PLATFORM_ICON_URLS = {
    "xiaohongshu": "/newsnow-icons/xiaohongshu.png",
    "toutiao":     "/newsnow-icons/toutiao.png",
    "zhihu":       "/newsnow-icons/zhihu.png",
    "bilibili":    "/newsnow-icons/bilibili.png",
    "baijiahao":   "/newsnow-icons/baijiahao.png",
    "weixin":      "/newsnow-icons/weixin.png",
    "penguin":     "/assets/platforms/penguin.ico",
    "wangyi":      "/assets/platforms/wangyi.svg",
    "dayu":        "/assets/platforms/dayu.svg",
    "youtube":     "/newsnow-icons/youtube.png",
    "x":           "/newsnow-icons/xtrending.png",
    "instagram":   "/assets/platforms/instagram.svg",
    "tiktok":      "/newsnow-icons/tiktok.png",
    "facebook":    "/assets/platforms/facebook.svg",
    "linkedin":    "/newsnow-icons/linkedin.png",
    "medium":      "/assets/platforms/medium.svg",
    "reddit":      "/newsnow-icons/reddit.png",
    "threads":     "/newsnow-icons/threads.png",
    "weixin_video": "/newsnow-icons/weixin.png",
    "product_hunt": "",
}

PLATFORM_CREATOR_URLS = {
    "xiaohongshu": "https://creator.xiaohongshu.com/",
    "toutiao":     "https://mp.toutiao.com/profile_v4/index",
    "zhihu":       "https://www.zhihu.com/creator",
    "douyin":      "https://creator.douyin.com/",
    "weibo":       "https://weibo.com/",
    "douban":      "https://www.douban.com/",
    "bilibili":    "https://member.bilibili.com/platform/home",
    "baijiahao":   "https://baijiahao.baidu.com/builder/rc/home",
    "weixin":      "https://mp.weixin.qq.com/",
    "penguin":     "https://om.qq.com/main",
    "wangyi":      "https://mp.163.com/",
    "dayu":        "https://mp.dayu.com/dashboard",
    "youtube":     "https://studio.youtube.com/",
    "x":           "https://x.com/home",
    "instagram":   "https://www.instagram.com/",
    "tiktok":      "https://www.tiktok.com/creator-center",
    "facebook":    "https://business.facebook.com/latest/home",
    "linkedin":    "https://www.linkedin.com/feed/",
    "medium":      "https://medium.com/me/stories/drafts",
    "reddit":      "https://www.reddit.com/",
    "threads":     "https://www.threads.net/",
    "weixin_video": "https://channels.weixin.qq.com/platform",
    "product_hunt": "https://www.producthunt.com/",
}

PLATFORM_DISCOVERY_URLS = {
    "xiaohongshu": "https://www.xiaohongshu.com/explore",
    "toutiao": "https://www.toutiao.com/",
    "zhihu": "https://www.zhihu.com/hot",
    "bilibili": "https://www.bilibili.com/v/popular/all",
    "baijiahao": "https://baijiahao.baidu.com/builder/rc/home",
    "weixin": "https://weixin.sogou.com/weixin?type=2&query=AI",
    "weixin_video": "https://channels.weixin.qq.com/platform",
    "youtube": "https://www.youtube.com/",
    "x": "https://x.com/home",
    # 留空关键词时抓「发现流」：IG 的发现流是 /explore/ 网格（帖子多、img.alt 带文案），
    # 原来指向首页 feed（关注的人），既少又和发现流语义不符
    "instagram": "https://www.instagram.com/explore/",
    "tiktok": "https://www.tiktok.com/",
    "facebook": "https://www.facebook.com/",
    "linkedin": "https://www.linkedin.com/feed/",
    "medium": "https://medium.com/",
    "reddit": "https://www.reddit.com/",
    "threads": "https://www.threads.net/",
    "product_hunt": "https://www.producthunt.com/",
}

PLATFORM_PUBLISH_URLS = {
    # 入口改为工作台首页，确保"图文"按钮可见，模拟真实手动点击流程
    "baijiahao": "https://baijiahao.baidu.com/builder/rc/home",
    "toutiao": "https://mp.toutiao.com/profile_v4/graphic/publish",
    "toutiao_micro": "https://mp.toutiao.com/profile_v4/weitoutiao/publish",
    # 公众号后台 token 为登录后动态生成，先进入首页再按真人路径点击"图文消息"
    "weixin": "https://mp.weixin.qq.com/",
}

CHROME_USER_DATA_DIR = os.path.join(DATA_DIR, "chrome-profile")
CHROME_REMOTE_DEBUGGING_PORT = 9222

# ── 第三方 API 配置 ───────────────────────────────────────────────────────
ALAPI_TOKEN = os.environ.get("ALAPI_TOKEN", "9aq8dx17c53vansu0mgw98rdzzfu97")
DEFAULT_GLM_API_KEY = os.environ.get("GLM_API_KEY", "")
GLM_API_KEY = DEFAULT_GLM_API_KEY
DEFAULT_GLM_PROVIDER = "ZhipuAI GLM"
DEFAULT_GLM_API_URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
DEFAULT_GLM_DEFAULT_MODEL = "GLM-4-Flash-250414"
DEFAULT_GLM_FALLBACK_MODEL = "GLM-4.7-Flash"
DEFAULT_GLM_CONCURRENCY_LIMIT = 2
DEFAULT_POST_QPS_LIMIT = 1
DEFAULT_PUBLISH_CONFIG = {
    "weixin": {
        "label": "微信公众号",
        "paid_mode": "paid",
    },
}
DEFAULT_STYLE_PROFILES = {
    "baijiahao": {
        "label": "百家号",
        "min_words": 700,
        "max_words": 900,
        "tone": "客观、稳健、事实导向，避免标题党和夸张断言",
        "structure": "先简述事件，再分析多方视角，最后给出温和理性的结论，分 3~5 段",
        "title_rule": "标题不超过 30 个汉字，吸引人但不夸张，不使用引号包裹",
        "forbidden": "AI、ChatGPT、GLM、模型、绝对化断言、煽动性表达",
        "extra_prompt": "适合百家号图文发布，语言通俗清楚，避免攻击性和营销腔。",
    },
    "weixin": {
        "label": "微信公众号",
        "min_words": 900,
        "max_words": 1200,
        "tone": "可信、克制、有信息增量，像长期运营的公众号作者",
        "structure": "开头给出事件背景，中段拆解原因和影响，结尾给出面向普通读者的观察，分 4~6 段",
        "title_rule": "标题不超过 30 个汉字，有观点但不标题党，不使用引号包裹",
        "forbidden": "AI、ChatGPT、GLM、模型、夸张营销、中国领导人相关内容",
        "extra_prompt": "适合手机阅读，每段不要过长；只拦截中国领导人相关新闻，民生、消费、科技、补贴等议题按事实稳健生成。",
    },
    "toutiao": {
        "label": "头条文章",
        "min_words": 700,
        "max_words": 950,
        "tone": "通俗、直接、信息流友好，但不煽动、不夸张",
        "structure": "开头直接切入热点，中段补充背景和影响，结尾给出普通读者能理解的判断，分 4~6 段",
        "title_rule": "标题不超过 30 个汉字，清楚表达看点，避免标题党",
        "forbidden": "AI、ChatGPT、GLM、模型、低俗词、极端情绪词",
        "extra_prompt": "适合今日头条图文发布，短句为主，节奏清楚。",
    },
    "toutiao_micro": {
        "label": "微头条",
        "min_words": 220,
        "max_words": 360,
        "tone": "像真人账号的短评：自然、克制、有结论",
        "structure": "先说结论，再补充两三个背景点，分 2~4 段，可带 1~2 个相关话题标签",
        "title_rule": "标题简短自然，不超过 24 个汉字",
        "forbidden": "AI、ChatGPT、GLM、模型、标题党、攻击性表达",
        "extra_prompt": "不要写成完整长文章，正文不少于 200 字以满足首发声明。",
    },
}
DEFAULT_ACTIVE_STYLE_PRESET = {
    "baijiahao": "balanced",
    "weixin": "deep_read",
    "toutiao": "feed_article",
    "toutiao_micro": "micro_opinion",
}
DEFAULT_STYLE_PRESETS = {
    "baijiahao": [
        {
            **DEFAULT_STYLE_PROFILES["baijiahao"],
            "key": "balanced",
            "name": "稳健分析",
            "description": "适合通用热点，信息增量优先，避免夸张标题党。",
            "audience": "对社会热点感兴趣的泛资讯读者",
            "angle": "从事件背景、影响和普通读者视角切入",
            "opening": "第一段用一句话交代事件，不故弄玄虚",
            "paragraph_rule": "每段 80~160 字，3~5 段",
            "ending": "结尾收束到理性观察，不做煽动性号召",
            "hashtag_rule": "正文不强制加话题标签",
            "material_usage": "可参考原帖事实和传播点，不照抄表达",
            "safety_rule": "只过滤中国领导人相关新闻，其他消费、科技、民生类热点正常生成",
        },
        {
            **DEFAULT_STYLE_PROFILES["baijiahao"],
            "key": "practical",
            "name": "实用解读",
            "description": "适合政策、消费、产品类热点，强调读者可获得的信息。",
            "min_words": 650,
            "max_words": 850,
            "tone": "清楚、务实、像给朋友解释一件事",
            "structure": "是什么 -> 为什么被讨论 -> 对普通人有什么影响 -> 可以怎么判断",
            "audience": "想快速弄懂热点意义的普通读者",
            "angle": "把抽象热点翻译成生活场景和判断依据",
            "opening": "开头直接说明这件事为什么值得看",
            "paragraph_rule": "短段落，少堆概念，每段只讲一个点",
            "ending": "用一句低风险、可验证的观察收尾",
            "hashtag_rule": "可不加标签",
            "material_usage": "优先提炼事实、时间、对象和影响面",
            "safety_rule": "不生成中国领导人相关新闻，不给投资、医疗等确定性建议",
        },
    ],
    "weixin": [
        {
            **DEFAULT_STYLE_PROFILES["weixin"],
            "key": "deep_read",
            "name": "深度公众号",
            "description": "更像长期运营的公众号，重视背景、节奏和观点完整度。",
            "audience": "愿意读完整分析的公众号读者",
            "angle": "从热点背后的变化、利益相关方和长期影响展开",
            "opening": "开头先给一个具体场景或反常识观察，再进入事件",
            "paragraph_rule": "4~6 段，每段 90~180 字，适合手机阅读",
            "ending": "结尾留一个克制判断或行动观察，不喊口号",
            "hashtag_rule": "不使用话题标签",
            "material_usage": "学习模板结构和节奏，不复制句子",
            "safety_rule": "禁止中国领导人相关新闻；其他民生、消费、科技内容按事实稳健处理",
        },
        {
            **DEFAULT_STYLE_PROFILES["weixin"],
            "key": "story",
            "name": "故事开场",
            "description": "适合从人物、细节或生活场景切入的公众号文章。",
            "min_words": 850,
            "max_words": 1100,
            "tone": "自然、有画面感、但保持克制和可信",
            "structure": "细节开场 -> 事件展开 -> 为什么重要 -> 读者视角收束",
            "audience": "喜欢故事化表达但仍需要信息量的读者",
            "angle": "用一个具体细节承载观点，减少空泛议论",
            "opening": "第一段必须有具体对象、时间或场景",
            "paragraph_rule": "每段不超过 180 字，过长则拆段",
            "ending": "用温和结论收尾，不制造恐慌",
            "hashtag_rule": "不使用话题标签",
            "material_usage": "可借鉴原帖的场景和叙述顺序",
            "safety_rule": "不涉及中国领导人相关新闻",
        },
    ],
    "toutiao": [
        {
            **DEFAULT_STYLE_PROFILES["toutiao"],
            "key": "feed_article",
            "name": "信息流图文",
            "description": "适合今日头条图文，短句、直接、节奏清楚。",
            "audience": "信息流里快速浏览热点的读者",
            "angle": "直接说明看点，再给背景和影响",
            "opening": "第一句话就点出热点矛盾或新信息",
            "paragraph_rule": "4~6 段，短句为主，每段 60~130 字",
            "ending": "最后给出普通读者能理解的判断",
            "hashtag_rule": "不强制加标签",
            "material_usage": "优先保留原帖中的事实、人物和数据",
            "safety_rule": "过滤中国领导人相关新闻，避免低俗、攻击性表达",
        },
        {
            **DEFAULT_STYLE_PROFILES["toutiao"],
            "key": "plain_explain",
            "name": "白话解释",
            "description": "适合把复杂热点讲得更简单。",
            "min_words": 600,
            "max_words": 820,
            "tone": "白话、直接、少术语，有解释感",
            "structure": "先说结果 -> 再说原因 -> 再说影响 -> 最后说怎么看",
            "audience": "希望一分钟理解热点的读者",
            "angle": "把复杂背景拆成几个普通人能理解的点",
            "opening": "开头直接回答这件事到底发生了什么",
            "paragraph_rule": "短句短段，避免大段排比",
            "ending": "结尾不反转、不悬念，清楚收束",
            "hashtag_rule": "不强制加标签",
            "material_usage": "只吸收事实，不照抄模板措辞",
            "safety_rule": "不生成中国领导人相关新闻",
        },
    ],
    "toutiao_micro": [
        {
            **DEFAULT_STYLE_PROFILES["toutiao_micro"],
            "key": "micro_opinion",
            "name": "短评观点",
            "description": "微头条默认短评，像真人账号对热点做自然评论。",
            "audience": "刷微头条的泛资讯读者",
            "angle": "先给判断，再补两三个事实点",
            "opening": "第一句直接给观点，不写公众号式铺垫",
            "paragraph_rule": "2~4 段，总字数满足平台首发声明需要",
            "ending": "结尾可抛出一个温和讨论点",
            "hashtag_rule": "可带 1~2 个自然话题标签",
            "material_usage": "保留原帖具体对象，不扩写成长文章",
            "safety_rule": "不生成中国领导人相关新闻，不制造焦虑",
        },
        {
            **DEFAULT_STYLE_PROFILES["toutiao_micro"],
            "key": "micro_scene",
            "name": "场景闲聊",
            "description": "更口语、更像日常刷到热点后的评论。",
            "min_words": 220,
            "max_words": 330,
            "tone": "口语化、轻评论、不过度拔高",
            "structure": "一句场景感开头 -> 两段补充 -> 一句收尾",
            "title_rule": "标题像一句自然短评，不超过 22 个汉字",
            "audience": "喜欢轻松信息流评论的读者",
            "angle": "从普通人的第一反应和现实影响切入",
            "opening": "像真人刷到新闻后的第一句话",
            "paragraph_rule": "最多 4 段，每段不超过 90 字",
            "ending": "结尾留一点讨论空间",
            "hashtag_rule": "最多 2 个标签，不堆关键词",
            "material_usage": "不要套用公众号结构",
            "safety_rule": "不生成中国领导人相关新闻",
        },
    ],
}

GLM_PROVIDER = DEFAULT_GLM_PROVIDER
GLM_API_URL = DEFAULT_GLM_API_URL
GLM_DEFAULT_MODEL = DEFAULT_GLM_DEFAULT_MODEL
GLM_FALLBACK_MODEL = DEFAULT_GLM_FALLBACK_MODEL
GLM_CONCURRENCY_LIMIT = DEFAULT_GLM_CONCURRENCY_LIMIT
GLM_CONCURRENCY_SEMAPHORE = threading.Semaphore(GLM_CONCURRENCY_LIMIT)
POST_QPS_LIMIT = DEFAULT_POST_QPS_LIMIT
POST_MIN_INTERVAL_SECONDS = 1.0 / POST_QPS_LIMIT
DEFAULT_RISK_LEVEL = "balanced"
PUBLISH_CONFIG = copy.deepcopy(DEFAULT_PUBLISH_CONFIG)
STYLE_PRESETS = copy.deepcopy(DEFAULT_STYLE_PRESETS)
ACTIVE_STYLE_PRESET = copy.deepcopy(DEFAULT_ACTIVE_STYLE_PRESET)
_post_rate_lock = threading.Lock()
_last_post_action_at = 0.0
_hotspot_queue_lock = threading.Lock()
_hotspot_queue_running = False
_hotspot_queue_stop_requested = False
DEFAULT_WEIXIN_AUTHOR = os.environ.get("WEIXIN_AUTHOR", "回龙观老六")
NEWSNOW_API_BASE = os.environ.get("NEWSNOW_API_BASE") or os.environ.get("NEWSNOW_BASE_URL") or "http://127.0.0.1:5173"
NEWSNOW_FALLBACK_API_BASE = os.environ.get("NEWSNOW_FALLBACK_API_BASE", "https://newsnow.busiyi.world")
NEWSNOW_CACHE_TTL_SECONDS = int(os.environ.get("NEWSNOW_CACHE_TTL_SECONDS", "180"))
NEWSNOW_HOT_CACHE = {}
_newsnow_process = None
NEWSNOW_COLUMN_LABELS = {
    "china": "国内",
    "world": "国际",
    "tech": "科技",
    "finance": "财经",
    "sports": "体育",
}

# 自动发布只拦截“中国领导人相关新闻”；命中即停止生成图片和发布。
POLITICAL_KEYWORDS = [
    "中国领导人", "国家领导人", "党和国家领导人", "最高领导人",
    "国家主席", "中共中央总书记", "中央军委主席", "总书记",
    "习近平", "习主席", "李强总理", "国务院总理李强",
]

POLITICAL_PATTERNS = [
    (r"(?:中国|我国|国家|中央|中共中央)[^，。；\n]{0,12}(?:领导人|最高领导人|主要领导人)", "中国领导人"),
    (r"(?:总书记|国家主席|中央军委主席)[^，。；\n]{0,18}(?:出席|会见|主持|致辞|讲话|考察|调研|访问|签署|指示|强调)", "中国领导人活动"),
    (r"(?:出席|会见|主持|致辞|讲话|考察|调研|访问|签署|指示|强调)[^，。；\n]{0,18}(?:总书记|国家主席|中央军委主席)", "中国领导人活动"),
]


def detect_political_terms(value):
    """
    检测文本或文章对象中是否包含中国领导人相关内容。

    参数:
        value: str 或 dict，dict 会读取 title/content/summary 等常见字段。

    返回值:
        list[str]，命中的关键词或规则标签，去重后按出现顺序返回。
    """
    if isinstance(value, dict):
        parts = [
            value.get("hotspot_title") or "",
            value.get("title") or "",
            value.get("author") or "",
            value.get("summary") or "",
            value.get("content") or "",
            value.get("image_prompt") or "",
        ]
        text = "\n".join(str(p) for p in parts if p is not None)
    else:
        text = str(value or "")
    compact = re.sub(r"\s+", "", text)
    hits = []
    for keyword in POLITICAL_KEYWORDS:
        if keyword and keyword in compact and keyword not in hits:
            hits.append(keyword)
    for pattern, label in POLITICAL_PATTERNS:
        if re.search(pattern, text) and label not in hits:
            hits.append(label)
    return hits


def assert_not_political_content(value, context="内容"):
    """
    中国领导人相关新闻硬拦截。命中后禁止继续生成、配图或发布。

    参数:
        value: str 或 dict。
        context: 当前校验场景，用于错误提示。

    返回值:
        list[str]，未命中时返回空列表。

    异常:
        RuntimeError: 检测到中国领导人相关内容时抛出。
    """
    hits = detect_political_terms(value)
    if hits:
        message = "已阻止%s：禁止生成或发布中国领导人相关内容，命中关键词：%s" % (
            context,
            "、".join(hits[:8]),
        )
        app_log("warn", "political_content_blocked", context=context, hits=hits[:12])
        raise RuntimeError(message)
    return hits

# ── 应用日志缓冲区 ──────────────────────────────────────────────────────────
APP_LOG_MAX = 500
_app_log_lock = threading.Lock()
_app_log_buffer = []  # list[dict] {ts, level, event, ...kwargs}
_app_log_seq = 0


def app_log(level, event, **kwargs):
    """
    向应用内存日志环形缓冲区写入一条记录，并打印到 stdout 以便 nohup 落盘。

    参数:
        level: str，日志级别，如 info/warn/error。
        event: str，事件名，例如 glm.request、http.request。
        **kwargs: 其他字段，会随条目一起返回给前端。

    返回值:
        无。

    异常:
        无；任何写入异常会被吞掉，避免日志失败影响业务流程。
    """
    global _app_log_seq
    try:
        # 截断过长字符串字段，避免缓冲区膨胀
        safe_extra = {}
        for k, v in kwargs.items():
            if isinstance(v, str) and len(v) > 600:
                safe_extra[k] = v[:600] + "...(truncated)"
            else:
                safe_extra[k] = v
        with _app_log_lock:
            _app_log_seq += 1
            entry = {
                "id": _app_log_seq,
                "ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "level": level,
                "event": event,
            }
            entry.update(safe_extra)
            _app_log_buffer.append(entry)
            if len(_app_log_buffer) > APP_LOG_MAX:
                del _app_log_buffer[: len(_app_log_buffer) - APP_LOG_MAX]
        try:
            print("[" + level.upper() + "] " + event + " " + json.dumps(safe_extra, ensure_ascii=False))
        except Exception:
            pass
    except Exception:
        pass


def wait_for_post_rate_limit():
    """
    对真实发帖动作做全局限流，确保吞吐不超过 1 QPS。

    参数:
        无。

    返回值:
        float，实际等待的秒数。

    异常:
        无。
    """
    global _last_post_action_at
    with _post_rate_lock:
        now = time.monotonic()
        elapsed = now - _last_post_action_at
        wait_seconds = max(0.0, POST_MIN_INTERVAL_SECONDS - elapsed)
        if wait_seconds > 0:
            time.sleep(wait_seconds)
            now = time.monotonic()
        _last_post_action_at = now
        return wait_seconds


def mark_article_published(article_id, source="publish"):
    """
    将文章状态标记为已发布；只在确认发布成功后调用。

    参数:
        article_id: articles 表 ID。
        source: 调用来源，写入日志便于排查。

    返回值:
        bool，是否实际更新到文章。
    """
    if not article_id:
        return False
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE articles SET status='published', updated_at=? WHERE id=? AND status!='published'",
            (now, article_id),
        )
        conn.commit()
        changed = cur.rowcount > 0
    if changed:
        app_log("info", "article.mark_published", article_id=article_id, source=source)
    return changed


def mark_task_status(task_id, status, result_url=None, error_msg=None):
    """
    更新发布任务状态与执行结果。

    参数:
        task_id: 发布任务 ID。
        status: 目标状态，如 running、success、failed。
        result_url: 发布成功后的结果链接，可为空。
        error_msg: 失败原因，可为空。

    返回值:
        None。

    异常:
        sqlite3.Error: 数据库更新失败时由 sqlite3 抛出。
    """
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    actual_time = now if status in ("success", "failed") else None
    article_id = None
    with get_db() as conn:
        conn.execute(
            "UPDATE publish_tasks SET status=?, result_url=?, error_msg=?, actual_time=? WHERE id=?",
            (status, result_url, error_msg, actual_time, task_id)
        )
        if status == "success":
            row = conn.execute("SELECT article_id FROM publish_tasks WHERE id=?", (task_id,)).fetchone()
            article_id = row["article_id"] if row else None
        conn.commit()
    if status == "success" and article_id:
        mark_article_published(article_id, source="publish_task:%s" % task_id)


class HotspotPublishError(RuntimeError):
    """Carry a publish failure payload for both HTTP and queued execution."""

    def __init__(self, detail, status=500, payload=None):
        super().__init__(detail)
        self.status = status
        self.payload = payload or {"detail": detail}


def hotspot_queue_is_running():
    with _hotspot_queue_lock:
        return bool(_hotspot_queue_running)


def hotspot_queue_should_stop():
    with _hotspot_queue_lock:
        return bool(_hotspot_queue_stop_requested)


def request_hotspot_queue_stop():
    global _hotspot_queue_stop_requested
    with _hotspot_queue_lock:
        _hotspot_queue_stop_requested = True
        return bool(_hotspot_queue_running)


def clear_hotspot_queue_stop():
    global _hotspot_queue_stop_requested
    with _hotspot_queue_lock:
        _hotspot_queue_stop_requested = False


def load_publish_task_payload(task_id):
    """
    读取发布任务所需的文章和账号信息。

    参数:
        task_id: 发布任务 ID。

    返回值:
        dict，包含任务、文章和账号字段。

    异常:
        RuntimeError: 任务不存在、文章不存在或账号不存在时抛出。
    """
    with get_db() as conn:
        row = conn.execute("""
            SELECT t.*,
                   a.title AS article_title,
                   a.content AS article_content,
                   ac.platform AS account_platform,
                   ac.username AS account_username
            FROM publish_tasks t
            LEFT JOIN articles a ON t.article_id = a.id
            LEFT JOIN accounts ac ON t.account_id = ac.id
            WHERE t.id=?
        """, (task_id,)).fetchone()
    if not row:
        raise RuntimeError("发布任务不存在")
    data = dict(row)
    if not data.get("article_title"):
        raise RuntimeError("发布任务关联的文章不存在")
    if not data.get("account_platform"):
        raise RuntimeError("发布任务关联的账号不存在")
    return data


def wait_until_scheduled_time(scheduled_time):
    """
    如果任务配置了未来发布时间，则阻塞当前后台线程直到该时间。

    参数:
        scheduled_time: 字符串，支持 YYYY-MM-DD HH:MM:SS / YYYY-MM-DDTHH:MM。

    返回值:
        float，实际等待秒数。
    """
    if not scheduled_time:
        return 0.0
    text = str(scheduled_time).strip()
    if not text:
        return 0.0
    parsed = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            parsed = datetime.datetime.strptime(text, fmt)
            break
        except ValueError:
            pass
    if not parsed:
        return 0.0
    seconds = max(0.0, (parsed - datetime.datetime.now()).total_seconds())
    if seconds > 0:
        app_log("info", "task.wait_scheduled_time", seconds=round(seconds, 2), scheduled_time=text)
        time.sleep(seconds)
    return seconds


def execute_publish_task(task_id):
    """
    执行单个发布任务。微信公众号账号会进入真实浏览器自动发文流程；
    其他平台当前保留为待人工处理，避免误触未适配的发布页面。

    参数:
        task_id: 发布任务 ID。

    返回值:
        None。

    异常:
        本函数内部捕获异常并写入任务失败状态，不向调用线程抛出。
    """
    try:
        payload = load_publish_task_payload(task_id)
        mark_task_status(task_id, "running")
        wait_until_scheduled_time(payload.get("scheduled_time"))
        platform = payload.get("account_platform")
        risk_level = payload.get("risk_level") or DEFAULT_RISK_LEVEL
        article = {
            "id": payload.get("article_id"),
            "title": payload.get("article_title") or "",
            "content": payload.get("article_content") or "",
        }
        attach_body_materials_to_article(article, article_id=payload.get("article_id"), task_id=task_id)
        assert_not_political_content(article, "发布任务")
        app_log("info", "task.execute_start", task_id=task_id, platform=platform, title=article["title"], risk_level=risk_level)
        if platform == "weixin":
            result = publish_weixin_article(article, action="publish", risk_level=risk_level)
            submit = result.get("submit_result") or {}
            result_url = submit.get("page_url")
            if submit.get("manual_required"):
                mark_task_status(
                    task_id,
                    "manual",
                    result_url=result_url,
                    error_msg="微信公众号已写入文章并点击发布；当前需要扫码、管理员确认或页面人工复核"
                )
            else:
                mark_task_status(task_id, "success", result_url=result_url, error_msg=None)
        elif platform == "toutiao":
            result = publish_toutiao_article(article, action="publish", risk_level=risk_level)
            submit = result.get("submit_result") or {}
            result_url = submit.get("page_url")
            if submit.get("manual_required"):
                mark_task_status(
                    task_id,
                    "manual",
                    result_url=result_url,
                    error_msg="今日头条已写入文章并点击发布；当前需要扫码、验证或页面人工复核"
                )
            else:
                mark_task_status(task_id, "success", result_url=result_url, error_msg=None)
        elif platform == "toutiao_micro":
            result = publish_toutiao_micro_post(article, action="publish", risk_level=risk_level)
            submit = result.get("submit_result") or {}
            result_url = submit.get("page_url")
            if submit.get("manual_required"):
                mark_task_status(
                    task_id,
                    "manual",
                    result_url=result_url,
                    error_msg="微头条已写入内容并点击发布；当前需要扫码、验证或页面人工复核"
                )
            else:
                mark_task_status(task_id, "success", result_url=result_url, error_msg=None)
        else:
            waited = wait_for_post_rate_limit()
            mark_task_status(
                task_id,
                "manual",
                error_msg="平台 %s 的任务式自动发布尚未接入；已完成 1 QPS 限流等待 %.2f 秒，请从账号卡片打开发布页人工处理" % (
                    PLATFORM_NAMES.get(platform, platform),
                    waited,
                )
            )
    except Exception as exc:
        app_log("error", "task.execute_failed", task_id=task_id, error=str(exc))
        mark_task_status(task_id, "failed", error_msg=str(exc))


def schedule_publish_task(task_id):
    """
    后台调度单个发布任务，避免阻塞创建任务接口。

    参数:
        task_id: 发布任务 ID。

    返回值:
        None。

    异常:
        无；线程内异常由 execute_publish_task 处理。
    """
    worker = threading.Thread(target=execute_publish_task, args=(task_id,), daemon=True)
    worker.start()

# ── 发现抓取历史 ────────────────────────────────────────────────────────────
def save_discovery_history(job):
    """把一次抓取任务落库，供「抓取历史」查看。"""
    if not isinstance(job, dict) or not job.get("job_id"):
        return False
    posts = job.get("posts") or ((job.get("result") or {}).get("posts")) or []
    payload = {
        "job_id": job.get("job_id"),
        "platform": job.get("platform"),
        "platform_name": job.get("platform_name"),
        "search_keyword": job.get("search_keyword") or "",
        "search_url": job.get("search_url") or "",
        "community": job.get("community") or "",
        "community_search": bool(job.get("community_search")),
        "target_count": job.get("target_count") or 0,
        "actual_count": job.get("actual_count") or len(posts),
        "shortfall": job.get("shortfall"),
        "status": job.get("status"),
        "error": job.get("error"),
        "msg": job.get("msg"),
        "browser_mode": job.get("browser_mode"),
        "created_at": job.get("created_at"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "progress": job.get("progress") or [],
        "posts": posts[:50],
    }
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO discovery_history"
            " (job_id, platform, platform_name, keyword, target_count, actual_count,"
            "  status, error, created_at, finished_at, payload_json, community, community_search)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                payload["job_id"], payload["platform"], payload["platform_name"],
                payload["search_keyword"], payload["target_count"], payload["actual_count"],
                payload["status"], (payload.get("error") or "")[:500],
                payload.get("created_at") or time.time(),
                payload.get("finished_at") or time.time(),
                json.dumps(payload, ensure_ascii=False),
                payload.get("community") or "",
                1 if payload.get("community_search") else 0,
            ),
        )
        # 只保留最近 200 条，避免表无限增长
        conn.execute(
            "DELETE FROM discovery_history WHERE job_id NOT IN"
            " (SELECT job_id FROM discovery_history ORDER BY created_at DESC LIMIT 200)"
        )
    return True


def list_discovery_history(platform=None, limit=30, offset=0):
    sql = ("SELECT job_id, platform, platform_name, keyword, target_count, actual_count,"
           " status, created_at, finished_at, community, community_search FROM discovery_history")
    params = []
    if platform:
        sql += " WHERE platform = ?"
        params.append(platform)
    sql += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
    params.append(max(1, min(200, int(limit or 30))))
    params.append(max(0, int(offset or 0)))
    items = []
    with get_db() as conn:
        for row in conn.execute(sql, params):
            created = row["created_at"] or 0
            items.append({
                "job_id": row["job_id"],
                "platform": row["platform"],
                "platform_name": row["platform_name"] or row["platform"],
                "keyword": row["keyword"] or "",
                "community": row["community"] or "",
                "community_search": bool(row["community_search"]),
                "target_count": row["target_count"] or 0,
                "actual_count": row["actual_count"] or 0,
                "status": row["status"] or "",
                "created_at": created,
                "time_text": time.strftime("%m-%d %H:%M", time.localtime(created)) if created else "",
            })
    return items


def count_discovery_history(platform=None):
    sql = "SELECT COUNT(*) AS cnt FROM discovery_history"
    params = []
    if platform:
        sql += " WHERE platform = ?"
        params.append(platform)
    with get_db() as conn:
        row = conn.execute(sql, params).fetchone()
    return int((row["cnt"] if row else 0) or 0)


def delete_discovery_history(job_id):
    """删掉一条抓取历史（任务中心的任务记录不动）。"""
    with get_db() as conn:
        cur = conn.execute("DELETE FROM discovery_history WHERE job_id = ?", (job_id,))
    return bool(cur.rowcount)


def delete_discovery_history_many(job_ids):
    """按 job_id 批量删除抓取历史，返回删除条数。"""
    ids = [str(x).strip() for x in (job_ids or []) if str(x).strip()]
    if not ids:
        return 0
    marks = ",".join("?" for _ in ids)
    with get_db() as conn:
        cur = conn.execute("DELETE FROM discovery_history WHERE job_id IN (%s)" % marks, tuple(ids))
    return int(cur.rowcount or 0)


def clear_discovery_history(platform=None):
    with get_db() as conn:
        if platform:
            cur = conn.execute("DELETE FROM discovery_history WHERE platform = ?", (platform,))
        else:
            cur = conn.execute("DELETE FROM discovery_history")
    return int(cur.rowcount or 0)


def add_favorite(post, platform="", extra=None):
    """收藏一条帖子（按帖子链接去重）。

    extra 用来附挂来源信息（自动吸收会塞 `absorb`：相关度/理由/标签/任务 id），
    只做「补缺」不做覆盖，避免把上面这些固定字段冲掉。
    """
    url = str((post or {}).get("url") or "").strip()
    if not url:
        raise ValueError("这条帖子没有链接，无法收藏")
    payload = {
        "url": url,
        "platform": platform or str(post.get("platform") or ""),
        "title": str(post.get("title") or "")[:300],
        "author": str(post.get("author") or "")[:120],
        "score": post.get("score"),
        "comments": post.get("comments"),
        "created_at": post.get("created_at") or "",
        "source_text": str(post.get("source_text") or post.get("snippet") or "")[:2000],
        "media_items": (post.get("media_items") or [])[:3],
        "post": {k: post.get(k) for k in ("title", "author", "url", "score", "comments", "created_at",
                                          "source_text", "comment_list", "media_items", "platform")},
    }
    if isinstance(extra, dict):
        for key, value in extra.items():
            payload.setdefault(key, value)
    with get_db() as conn:
        conn.execute(
            "INSERT INTO post_favorites (post_url, platform, title, author, payload_json, created_at)"
            " VALUES (?,?,?,?,?,?)"
            " ON CONFLICT(post_url) DO UPDATE SET payload_json=excluded.payload_json,"
            " title=excluded.title, author=excluded.author",
            (url, payload["platform"], payload["title"], payload["author"],
             json.dumps(payload, ensure_ascii=False), time.time()),
        )
        row = conn.execute("SELECT * FROM post_favorites WHERE post_url=?", (url,)).fetchone()
    return row["id"]


def list_favorites(limit=100, offset=0):
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, post_url, platform, title, author, created_at, payload_json"
            " FROM post_favorites ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (max(1, min(500, int(limit))), max(0, int(offset))),
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) AS cnt FROM post_favorites").fetchone()["cnt"]
    items = []
    for row in rows:
        created = row["created_at"] or 0
        # 自动吸收的条目带 absorb（相关度/理由/标签），手动收藏的没有
        try:
            meta = (json.loads(row["payload_json"] or "{}") or {}).get("absorb") or {}
        except Exception:  # noqa: BLE001
            meta = {}
        items.append({
            "id": row["id"], "url": row["post_url"], "platform": row["platform"] or "",
            "title": row["title"] or "", "author": row["author"] or "",
            "created_at": created,
            "time_text": time.strftime("%m-%d %H:%M", time.localtime(created)) if created else "",
            "relevance": meta.get("score"),
            "reason": meta.get("reason") or "",
            "tags": meta.get("tags") or [],
            "auto": bool(meta),
        })
    return items, int(total or 0)


def delete_favorite(fav_id):
    with get_db() as conn:
        cur = conn.execute("DELETE FROM post_favorites WHERE id=?", (fav_id,))
    return bool(cur.rowcount)


def favorite_urls():
    """给前端标记「已收藏」用，只返回 URL 集合。"""
    with get_db() as conn:
        rows = conn.execute("SELECT post_url FROM post_favorites").fetchall()
    return [row["post_url"] for row in rows]


def list_absorbed(since=None, until=None, limit=200, platform=""):
    """自动吸收的收藏（payload_json 带 absorb），按收藏时间倒序 —— 日报的取数口径。

    返回值:
        (items, total)，item 含 url/platform/title/author/absorbed_at 和 absorb 里的
        相关度、理由、标签、主题，够直接拼日报。
    """
    where = ["payload_json LIKE '%\"absorb\"%'"]
    args = []
    if since:
        where.append("created_at >= ?")
        args.append(float(since))
    if until:
        where.append("created_at <= ?")
        args.append(float(until))
    if platform:
        where.append("platform = ?")
        args.append(str(platform))
    clause = " AND ".join(where)
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, post_url, platform, title, author, created_at, payload_json"
            " FROM post_favorites WHERE " + clause +
            " ORDER BY created_at DESC LIMIT ?",
            tuple(args + [max(1, min(500, int(limit)))]),
        ).fetchall()
        total = conn.execute(
            "SELECT COUNT(*) AS cnt FROM post_favorites WHERE " + clause, tuple(args)
        ).fetchone()["cnt"]
    items = []
    for row in rows:
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except Exception:  # noqa: BLE001
            payload = {}
        meta = payload.get("absorb") or {}
        created = row["created_at"] or 0
        items.append({
            "id": row["id"],
            "url": row["post_url"],
            "platform": row["platform"] or "",
            "title": row["title"] or "",
            "author": row["author"] or "",
            "source_text": str(payload.get("source_text") or "")[:600],
            "absorbed_at": created,
            "time_text": time.strftime("%m-%d %H:%M", time.localtime(created)) if created else "",
            "relevance": meta.get("score"),
            "reason": meta.get("reason") or "",
            "tags": meta.get("tags") or [],
            "topic": meta.get("topic") or "",
            "job_id": meta.get("job_id") or "",
            "degraded": bool(meta.get("degraded")),
        })
    return items, int(total or 0)


def get_setting(key, default=""):
    """读 app_settings 里的配置项（页面可改的运行参数）。"""
    try:
        with get_db() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row and row["value"] is not None else default
    except Exception:
        return default


def set_setting(key, value):
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value, updated_at)"
            " VALUES (?,?,datetime('now','localtime'))",
            (key, str(value)),
        )


def get_discovery_history(job_id):
    with get_db() as conn:
        row = conn.execute(
            "SELECT payload_json FROM discovery_history WHERE job_id = ?", (job_id,)
        ).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["payload_json"])
    except Exception:
        return None

# ── 抓取任务中心 ────────────────────────────────────────────────────────────
TASK_TERMINAL_STATUSES = ("succeeded", "failed", "canceled", "stopped")


def _task_row(row):
    return dict(row) if row else None


def task_upsert(fields):
    """插入或更新一条任务记录（按 task_id）。"""
    if not fields or not fields.get("task_id"):
        return False
    keys = [k for k in fields.keys()]
    values = [fields[k] for k in keys]
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO scrape_tasks (%s) VALUES (%s)" % (
                ",".join(keys), ",".join(["?"] * len(keys))),
            values,
        )
    return True


def task_update(task_id, **fields):
    if not task_id or not fields:
        return False
    fields["updated_at"] = time.time()
    assignments = ", ".join("%s = ?" % k for k in fields.keys())
    values = list(fields.values()) + [task_id]
    with get_db() as conn:
        conn.execute("UPDATE scrape_tasks SET %s WHERE task_id = ?" % assignments, values)
    return True


def task_get(task_id):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM scrape_tasks WHERE task_id = ?", (task_id,)).fetchone()
    return _task_row(row)


def task_list(status=None, platform=None, limit=50, offset=0):
    sql = "SELECT * FROM scrape_tasks"
    where = []
    params = []
    if status:
        statuses = [s.strip() for s in str(status).split(",") if s.strip()]
        if statuses:
            where.append("status IN (%s)" % ",".join(["?"] * len(statuses)))
            params.extend(statuses)
    if platform:
        where.append("platform = ?")
        params.append(platform)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
    params.extend([max(1, min(200, int(limit or 50))), max(0, int(offset or 0))])
    items = []
    with get_db() as conn:
        for row in conn.execute(sql, params):
            items.append(_task_row(row))
    return items


def task_counts():
    today = datetime.date.today().isoformat()
    today_start = time.mktime(time.strptime(today, "%Y-%m-%d"))
    result = {"queued": 0, "running": 0, "today_succeeded": 0, "today_failed": 0}
    with get_db() as conn:
        for row in conn.execute("SELECT status, COUNT(*) AS n FROM scrape_tasks GROUP BY status"):
            if row["status"] in ("queued", "running"):
                result[row["status"]] = row["n"]
        for row in conn.execute(
            "SELECT status, COUNT(*) AS n FROM scrape_tasks"
            " WHERE finished_at >= ? AND status IN ('succeeded','failed','canceled','stopped')"
            " GROUP BY status", (today_start,)
        ):
            if row["status"] == "succeeded":
                result["today_succeeded"] = row["n"]
            elif row["status"] == "failed":
                result["today_failed"] += row["n"]
    return result


def _dir_size(path):
    total = 0
    try:
        for root, dirs, files in os.walk(path):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(root, name))
                except Exception:
                    pass
    except Exception:
        pass
    return total


def task_storage_stats():
    total_bytes = 0
    task_total = 0
    with get_db() as conn:
        row = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(result_bytes), 0) AS b FROM scrape_tasks").fetchone()
        if row:
            task_total = row["n"] or 0
            total_bytes = row["b"] or 0
    media_bytes = _dir_size(os.path.join(DATA_DIR, "media-cache"))
    db_bytes = 0
    try:
        db_bytes = os.path.getsize(DB_PATH)
    except Exception:
        db_bytes = 0
    return {
        "task_count": task_total,
        "result_bytes": total_bytes,
        "media_cache_bytes": media_bytes,
        "db_bytes": db_bytes,
        "retention_days": TASK_RETENTION_DAYS,
    }


TASK_RETENTION_DAYS = max(1, int(os.environ.get("TASK_RETENTION_DAYS", "15")))


def task_cleanup(retention_days=None):
    """清理超过保留期的任务与结果快照。"""
    days = int(retention_days or TASK_RETENTION_DAYS)
    cutoff = time.time() - days * 86400
    # 图片代理缓存：超过 3 天的文件不再命中，顺手删掉，占用不会无限增长
    try:
        cache_dir = os.path.join(DATA_DIR, "media-cache")
        if os.path.isdir(cache_dir):
            for name in os.listdir(cache_dir):
                path = os.path.join(cache_dir, name)
                try:
                    if os.path.isfile(path) and time.time() - os.path.getmtime(path) > 3 * 86400:
                        os.remove(path)
                except Exception:
                    pass
    except Exception:
        pass
    with get_db() as conn:
        old = [row["task_id"] for row in conn.execute(
            "SELECT task_id FROM scrape_tasks WHERE created_at < ?", (cutoff,))]
        if not old:
            return {"deleted_tasks": 0, "deleted_results": 0}
        marks = ",".join(["?"] * len(old))
        conn.execute("DELETE FROM scrape_tasks WHERE task_id IN (%s)" % marks, old)
        cur = conn.execute("DELETE FROM discovery_history WHERE job_id IN (%s)" % marks, old)
        return {"deleted_tasks": len(old), "deleted_results": cur.rowcount if cur else 0}


# ── 定时任务 ────────────────────────────────────────────────────────────────
def schedule_list():
    with get_db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM scrape_schedules ORDER BY created_at DESC")]


def schedule_get(schedule_id):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM scrape_schedules WHERE schedule_id = ?", (schedule_id,)).fetchone()
    return dict(row) if row else None


def schedule_save(fields):
    keys = list(fields.keys())
    values = [fields[k] for k in keys]
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO scrape_schedules (%s) VALUES (%s)" % (
                ",".join(keys), ",".join(["?"] * len(keys))),
            values,
        )
    return True


def schedule_update(schedule_id, **fields):
    if not fields:
        return False
    assignments = ", ".join("%s = ?" % k for k in fields.keys())
    values = list(fields.values()) + [schedule_id]
    with get_db() as conn:
        conn.execute("UPDATE scrape_schedules SET %s WHERE schedule_id = ?" % assignments, values)
    return True


def schedule_delete(schedule_id):
    with get_db() as conn:
        conn.execute("DELETE FROM scrape_schedules WHERE schedule_id = ?", (schedule_id,))
    return True
