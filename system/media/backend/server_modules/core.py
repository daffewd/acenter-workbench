# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.

# ── 数据库 ──────────────────────────────────────────────────────────────────
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    with get_db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS accounts (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            platform    TEXT NOT NULL,
            nickname    TEXT,
            username    TEXT NOT NULL,
            status      TEXT DEFAULT 'active',
            cookie_json TEXT,
            last_login  TEXT,
            created_at  TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(platform, username)
        );
        -- 手动粘贴的平台 Cookie（账号管理页「Cookie」区保存）。
        -- 和 account 表分开：未绑定账号的平台也能先存一份用于爬取；
        -- 每个平台一行，后粘的覆盖先粘的（source='paste' / 'browser'）。
        CREATE TABLE IF NOT EXISTS platform_cookies (
            platform   TEXT PRIMARY KEY,
            cookie     TEXT NOT NULL,
            source     TEXT DEFAULT 'paste',
            note       TEXT,
            updated_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS articles (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            title       TEXT NOT NULL,
            content     TEXT,
            summary     TEXT,            status      TEXT DEFAULT 'draft',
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
        -- 本地文章 ↔ 平台作品的对应关系。
        -- 没有这张表之前，本地和平台之间只能靠标题模糊匹配（analytics 的阈值只有 6 个字），
        -- 同一热点生成的几篇稿子标题高度相似，拿标题去平台删文章是会删错的。
        -- item_id 由发布成功后的平台反查拿到（头条 /mp/agw/article/list、百家号 pcui/article/lists 都会返回）。
        CREATE TABLE IF NOT EXISTS article_platform_posts (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            article_id      INTEGER NOT NULL,
            platform        TEXT NOT NULL,
            item_id         TEXT,
            url             TEXT,
            title_snapshot  TEXT,
            platform_status TEXT,
            status_code     TEXT,
            is_draft        INTEGER DEFAULT 0,
            deleted_at      TEXT,
            raw_json        TEXT,
            synced_at       TEXT,
            created_at      TEXT DEFAULT (datetime('now','localtime')),
            updated_at      TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(article_id, platform, item_id)
        );
        CREATE TABLE IF NOT EXISTS hotspots (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            title       TEXT NOT NULL,
            platform    TEXT NOT NULL,
            heat_score  INTEGER,
            url         TEXT,
            fetched_at  TEXT DEFAULT (datetime('now','localtime'))
        );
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
        CREATE TABLE IF NOT EXISTS platform_daily_income (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            platform            TEXT NOT NULL,
            account_id          INTEGER,
            income_date         TEXT NOT NULL,
            income              REAL DEFAULT 0,
            currency            TEXT DEFAULT 'CNY',
            source              TEXT,
            raw_text            TEXT,
            source_snapshot_id  INTEGER,
            created_at          TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(platform, account_id, income_date, source)
        );
        CREATE TABLE IF NOT EXISTS platform_daily_metrics (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            platform            TEXT NOT NULL,
            account_id          INTEGER,
            metric_date         TEXT NOT NULL,
            impressions         INTEGER DEFAULT 0,
            reads               INTEGER DEFAULT 0,
            likes               INTEGER DEFAULT 0,
            comments            INTEGER DEFAULT 0,
            shares              INTEGER DEFAULT 0,
            followers_delta     INTEGER DEFAULT 0,
            source              TEXT,
            raw_text            TEXT,
            created_at          TEXT DEFAULT (datetime('now','localtime')),
            updated_at          TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(platform, account_id, metric_date)
        );
        CREATE INDEX IF NOT EXISTS idx_platform_daily_metrics_date
            ON platform_daily_metrics(platform, metric_date);
        CREATE TABLE IF NOT EXISTS topic_center_analysis (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            analysis_type   TEXT NOT NULL,
            platform        TEXT DEFAULT '',
            result_json     TEXT,
            generated_at    TEXT DEFAULT (datetime('now','localtime')),
            created_at      TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE INDEX IF NOT EXISTS idx_topic_center_analysis_key
            ON topic_center_analysis(analysis_type, platform, generated_at);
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
        CREATE INDEX IF NOT EXISTS idx_platform_daily_income_date
            ON platform_daily_income(platform, income_date);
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
        CREATE TABLE IF NOT EXISTS xhs_favorites (
            note_id        TEXT PRIMARY KEY,
            title          TEXT,
            author         TEXT,
            author_id      TEXT,
            note_type      TEXT,
            cover          TEXT,
            url            TEXT,
            liked_count    TEXT,
            desc           TEXT,
            tags_json      TEXT,
            images_json    TEXT,
            content_hash   TEXT,
            summary_json   TEXT,
            summary_at     TEXT,
            board_name     TEXT,
            first_seen_at  TEXT,
            last_sync_at   TEXT,
            detail_status  TEXT DEFAULT 'pending',
            fail_count     INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_xhs_favorites_status
            ON xhs_favorites(detail_status);
        CREATE INDEX IF NOT EXISTS idx_xhs_favorites_first
            ON xhs_favorites(first_seen_at);
        CREATE TABLE IF NOT EXISTS xhs_fav_summaries (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            scope        TEXT NOT NULL,
            scope_key    TEXT NOT NULL,
            result_json  TEXT NOT NULL,
            model        TEXT,
            source_count INTEGER,
            generated_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_xhs_fav_summaries_uniq
            ON xhs_fav_summaries(scope, scope_key);
        CREATE TABLE IF NOT EXISTS xhs_fav_sync_state (
            key        TEXT PRIMARY KEY,
            value      TEXT,
            updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS xhs_fav_todos (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            todo_id   INTEGER,
            title     TEXT NOT NULL,
            note_ids  TEXT,
            created_at TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_xhs_fav_todos_title
            ON xhs_fav_todos(title);
        -- 小红书收藏 → GitHub 项目下载（xhs_github.py）
        -- 一条笔记可能抽出多个候选（正文里提了好几个项目），所以主键是自增 id，
        -- 靠 (note_id, query) 唯一索引做幂等：重跑扫描不会重复插。
        CREATE TABLE IF NOT EXISTS xhs_fav_gh_repos (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            note_id        TEXT NOT NULL,
            note_title     TEXT,
            query          TEXT,                     -- 抽出来的线索（owner/repo 或项目名）
            source         TEXT,                     -- link | llm[:owner] | none | risk
            confidence     REAL DEFAULT 0,
            evidence       TEXT,                     -- 正文里定位它的原话
            full_name      TEXT DEFAULT '',          -- resolve 后确定的 owner/repo
            html_url       TEXT DEFAULT '',
            description    TEXT DEFAULT '',
            stars          INTEGER DEFAULT 0,
            default_branch TEXT DEFAULT '',
            status         TEXT DEFAULT 'candidate',  -- candidate|resolved|ok|failed|notfound|none
            local_path     TEXT DEFAULT '',
            size_bytes     INTEGER DEFAULT 0,
            file_count     INTEGER DEFAULT 0,
            error          TEXT DEFAULT '',
            attempts       INTEGER DEFAULT 0,
            created_at     TEXT,
            updated_at     TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_xhs_fav_gh_uniq
            ON xhs_fav_gh_repos(note_id, query);
        CREATE INDEX IF NOT EXISTS idx_xhs_fav_gh_status
            ON xhs_fav_gh_repos(status);
        CREATE INDEX IF NOT EXISTS idx_xhs_fav_gh_full
            ON xhs_fav_gh_repos(full_name);
        -- 发现热帖的抓取历史：每跑完一次抓取留一份快照（重启不丢、不覆盖上一轮）。
        -- posts 全量走 zlib 压缩存 BLOB（30 条帖子含图片/评论约 200-400KB，压完 ~40KB）；
        -- summary_json 只放列表页要显示的小字段（条数/筛选/前几条标题/耗时）。
        CREATE TABLE IF NOT EXISTS discovery_snapshots (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id         TEXT,
            platform       TEXT NOT NULL,
            platform_name  TEXT,
            browser_mode   TEXT,
            risk_level     TEXT,
            target_count   INTEGER DEFAULT 0,
            actual_count   INTEGER DEFAULT 0,
            post_count     INTEGER DEFAULT 0,
            media_count    INTEGER DEFAULT 0,
            comment_count  INTEGER DEFAULT 0,
            duration_ms    INTEGER DEFAULT 0,
            form_json      TEXT,
            summary_json   TEXT,
            posts_z        BLOB,
            created_at     TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE INDEX IF NOT EXISTS idx_discovery_snap_platform
            ON discovery_snapshots(platform, id DESC);
        CREATE INDEX IF NOT EXISTS idx_discovery_snap_created
            ON discovery_snapshots(created_at);
        """)
        existing_queue_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(hotspot_publish_queue)").fetchall()
        }
        if "style_key" not in existing_queue_cols:
            conn.execute("ALTER TABLE hotspot_publish_queue ADD COLUMN style_key TEXT")
        # 定时发布（风格中心「定时」按钮）：status='scheduled' 的行在到点前不会被
        # dp_drafted_rows 捡走，到点由 _style_schedule_loop 翻成 drafted 再发。
        if "scheduled_at" not in existing_queue_cols:
            conn.execute("ALTER TABLE hotspot_publish_queue ADD COLUMN scheduled_at TEXT")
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
        # 小红书收藏「单篇提炼」结果（gist 主要内容 / value 对我的帮助 / todos 可执行事项）
        existing_fav_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(xhs_favorites)").fetchall()
        }
        for col_name, col_sql in [("insight_json", "TEXT"), ("insight_at", "TEXT")]:
            if col_name not in existing_fav_cols:
                conn.execute("ALTER TABLE xhs_favorites ADD COLUMN %s %s" % (col_name, col_sql))
        conn.commit()
    print("[OK] 数据库初始化完成:", DB_PATH)


# ── 工具 ────────────────────────────────────────────────────────────────────
# ⚠️ 这个 PLATFORM_NAMES 是全站（账号管理页 / 分析 / 风控 / 发现）唯一的平台名单，
#    server_modules 下所有文件是 exec 进同一个命名空间的，任何模块再定义一个同名变量
#    都会把它整份覆盖掉（2026-09 曾因 value_analysis.py 定义了自己的 8 平台 PLATFORM_NAMES，
#    导致账号管理页只剩 8 个平台、海外平台全部消失、抖音/快手被误分到海外组）。
#    新增平台请只改这里，其他模块要用请用带前缀的局部名（如 TOPIC_PLATFORM_NAMES）。
PLATFORM_NAMES = {
    "xiaohongshu": "小红书",
    "toutiao":     "今日头条",
    "zhihu":       "知乎",
    "bilibili":    "B站",
    "douyin":      "抖音",
    "kuaishou":    "快手",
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
}

PLATFORM_GROUPS = {
    "xiaohongshu": "domestic",
    "toutiao": "domestic",
    "toutiao_micro": "domestic",
    "zhihu": "domestic",
    "bilibili": "domestic",
    "douyin": "domestic",
    "kuaishou": "domestic",
    "baijiahao": "domestic",
    "weixin": "domestic",
    "weixin_video": "domestic",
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
}

PLATFORM_GROUP_LABELS = {
    "domestic": "国内平台",
    "overseas": "海外平台",
}

PLATFORM_LOGIN_URLS = {
    "xiaohongshu": "https://www.xiaohongshu.com/explore",
    "toutiao":     "https://mp.toutiao.com/auth/page/login",
    "zhihu":       "https://www.zhihu.com/signin",
    "bilibili":    "https://passport.bilibili.com/login",
    "douyin":      "https://creator.douyin.com/",
    "kuaishou":    "https://cp.kuaishou.com/",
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
}

# 账号管理卡片里的平台图标。
# 原来大半指向 newsnow 那套共享图标，实测多数只有 32×32（xiaohongshu/baijiahao 甚至是
# 伪装成 .png 的 16/32 ICO），卡片显示 32 CSS px，在 2x 屏上要 64 物理像素才够，
# 所以一律发虚。这里改成：能用矢量的用 SVG，其余用重新抓的 256×256 PNG。
PLATFORM_ICON_URLS = {
    "xiaohongshu": "/assets/platforms/xiaohongshu_hi.png",   # 256，官方 apple-touch-icon 180 放大
    "toutiao":     "/assets/platforms/toutiao_hi.png",        # 256，官方 favicon.ico 内 256 帧
    "zhihu":       "/assets/platforms/zhihu_hi.png",          # 256，官方 apple-touch-icon-152
    "bilibili":    "/newsnow-icons/bilibili.png",             # 128，官方 512 那张是带「WEB」角标的粉色应用图标，不合用
    "douyin":      "/assets/platforms/douyin.svg",             # 矢量，官方音符（simple-icons tiktok 同形）黑底白音符
    "kuaishou":    "/assets/platforms/kuaishou.svg",           # 矢量，官方摄像机 logo，橙 #ff4906 底白 logo
    "baijiahao":   "/newsnow-icons/baidu.png",                # 128，百度官方只有 32，这张最大
    "weixin":      "/newsnow-icons/weixin_gzh.png",           # 512，够用
    "penguin":     "/assets/platforms/penguin.ico",           # 32，om.qq.com 只有 32，没有更大的
    "wangyi":      "/assets/platforms/wangyi.svg",
    "dayu":        "/assets/platforms/dayu.svg",
    "youtube":     "/assets/platforms/youtube.svg",
    "x":           "/assets/platforms/x.svg",
    "instagram":   "/assets/platforms/instagram.svg",
    "tiktok":      "/assets/platforms/tiktok.svg",
    "facebook":    "/assets/platforms/facebook.svg",
    "linkedin":    "/assets/platforms/linkedin.svg",
    "medium":      "/assets/platforms/medium.svg",
    "reddit":      "/assets/platforms/reddit_hi.png",          # 256，官方 512 缩下来（现行橙色 Snoo）
    "threads":     "/newsnow-icons/threads.png",               # ICO 最大 64，threads.com 拿不到更大的
    "weixin_video": "/newsnow-icons/weixin_video.png",         # 512，够用
}

# 平台的「消费端首页」——就是普通用户刷内容那个页面，跟创作者后台是两回事。
# 账号管理里点平台图标走这个，方便直接去平台上看内容找灵感。
# 有几个平台的消费端只在 App 里（公众号的「看一看」、视频号的信息流），
# Web 端没有对应页面，这里只能退回它们的创作/官方入口，注释里写清楚原因。
PLATFORM_HOME_URLS = {
    "xiaohongshu": "https://www.xiaohongshu.com/explore",
    "douyin":      "https://www.douyin.com/",
    "kuaishou":    "https://www.kuaishou.com/",
    "toutiao":     "https://www.toutiao.com/",
    "zhihu":       "https://www.zhihu.com/",
    "bilibili":    "https://www.bilibili.com/",
    "baijiahao":   "https://www.baidu.com/",              # 百家号的消费端就是百度搜索/百度 App
    "weixin":      "https://mp.weixin.qq.com/",           # 公众号没有 Web 消费端（看一看只在 App），退回后台
    "weixin_video": "https://channels.weixin.qq.com/",    # 视频号信息流只在 App，退回助手页
    "penguin":     "https://new.qq.com/",
    "wangyi":      "https://www.163.com/",
    "dayu":        "https://news.uc.cn/",                 # 大鱼号内容分发到 UC 头条
    "youtube":     "https://www.youtube.com/",
    "x":           "https://x.com/home",
    "instagram":   "https://www.instagram.com/",
    "tiktok":      "https://www.tiktok.com/foryou",
    "facebook":    "https://www.facebook.com/",
    "linkedin":    "https://www.linkedin.com/feed/",
    "medium":      "https://medium.com/",
    "reddit":      "https://www.reddit.com/",
    "threads":     "https://www.threads.net/",
}

PLATFORM_CREATOR_URLS = {
    "xiaohongshu": "https://creator.xiaohongshu.com/",
    "toutiao":     "https://mp.toutiao.com/profile_v4/index",
    "zhihu":       "https://www.zhihu.com/creator",
    "bilibili":    "https://member.bilibili.com/platform/home",
    "douyin":      "https://creator.douyin.com/creator-micro/home",
    "kuaishou":    "https://cp.kuaishou.com/article/publish/video",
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
}

PLATFORM_DISCOVERY_URLS = {
    "xiaohongshu": "https://www.xiaohongshu.com/explore",
    "toutiao": "https://www.toutiao.com/",
    "zhihu": "https://www.zhihu.com/hot",
    "bilibili": "https://www.bilibili.com/v/popular/all",
    "baijiahao": "https://baijiahao.baidu.com/builder/rc/home",
    "weixin": "https://weixin.sogou.com/",
    "weixin_video": "https://channels.weixin.qq.com/platform",
    "youtube": "https://www.youtube.com/",
    "x": "https://x.com/home",
    "instagram": "https://www.instagram.com/",
    "tiktok": "https://www.tiktok.com/",
    "facebook": "https://www.facebook.com/",
    "linkedin": "https://www.linkedin.com/feed/",
    "medium": "https://medium.com/",
    "reddit": "https://www.reddit.com/",
    "threads": "https://www.threads.net/",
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
DEFAULT_GLM_API_KEY = os.environ.get("GLM_API_KEY", "ea9c5837a3a74231b0ac40ffc3cdbe18.L4KIiTAUa0b2utIS")
GLM_API_KEY = DEFAULT_GLM_API_KEY
DEFAULT_GLM_PROVIDER = "AgnesAI"
DEFAULT_GLM_API_URL = "https://apihub.agnes-ai.com/v1/chat/completions"
DEFAULT_GLM_DEFAULT_MODEL = "agnes-2.5-flash"
DEFAULT_GLM_FALLBACK_MODEL = "agnes-2.0-flash"
DEFAULT_GLM_CONCURRENCY_LIMIT = 2
DEFAULT_POST_QPS_LIMIT = 1
DEFAULT_PUBLISH_CONFIG = {
    "weixin": {
        "label": "微信公众号",
        # 默认不开付费：paid 会把文章设成「单篇付费 · 试读 0%」，不付费一个字都看不到。
        # 合法取值只有 paid / free（settings_human.py:300-308 校验）。
        "paid_mode": "free",
    },
}
DEFAULT_STYLE_PROFILES = {
    # persona / voice_habit 是 2026-11-04 新增的两个字段：先定「谁在写」，再谈语气和结构。
    # 之前只有 tone（客观、稳健、可信）这类形容词，模型无从落到具体人身上，
    # 结果一律写成平台通稿。人设写具体（有职业、有位置、有毛病），文字才有人味。
    "baijiahao": {
        "label": "百家号",
        "min_words": 900,
        "max_words": 1100,
        "persona": "长期关注民生和就业话题的写作者。不算专家，但看得多想得多，写东西的习惯是把话说清楚、把判断亮出来，不绕。",
        "voice_habit": "开门见山，第一句就把结论或最关键的事实摆出来；句子短；不写景、不铺垫、不编故事。",
        "tone": "像个懂行的人在跟你交底：有判断、说人话、不端着",
        "structure": "第一句给结论或最关键的事实，接着分两三层把理由和依据讲透，中间直接对读者说一句『你要是…』，最后给一句能记住的判断；4~5 段，其中至少两段写到 180 字以上，另可留一段只有一两句话",
        "title_rule": "标题不超过 30 个汉字，说具体的事或给明确判断，不用『重磅』『震惊』这类词，不用引号包裹",
        "forbidden": "AI、ChatGPT、GLM、模型、绝对化断言、煽动性表达、赋能/抓手/闭环",
        "extra_prompt": "适合百家号图文发布。宁可朴素，也不要写成行业分析稿；宁可少写一个例子，也不许编例子。",
    },
    "weixin": {
        "label": "微信公众号",
        "min_words": 1100,
        "max_words": 1400,
        "persona": "做了几年行业报道的自由撰稿人，现在自己写公众号，读者多是同行和一批老读者。在意把事讲清楚，也在意别把读者当外行。",
        "voice_habit": "开头先给判断或一组关键事实，再用两三层材料把它拆开；有判断但会交代反面；不喊口号，不用『我们有理由相信』。",
        "tone": "像一个跑过现场的人在跟你复盘：信息密度高、判断留余地、不煽情",
        "structure": "第一段给判断或最关键的几个事实，中段分两三层拆开讲（每层都带实打实的信息），结尾落到一件具体的事或一句没说完的判断；4~6 段，其中至少三段写到 180 字以上",
        "title_rule": "标题不超过 30 个汉字，有观点但不用『深度』『一文读懂』这类字眼，不用引号包裹",
        "forbidden": "AI、ChatGPT、GLM、模型、夸张营销、中国领导人相关内容、赋能/抓手/闭环",
        "extra_prompt": "适合手机阅读，每段不要过长。只拦截中国领导人相关新闻，民生、消费、科技、补贴等议题按事实稳健生成。",
    },
    "toutiao": {
        "label": "头条文章",
        "min_words": 900,
        "max_words": 1150,
        "persona": "一个长期看新闻、爱在评论区跟人掰扯的作者。写东西图个直白痛快，不懂的就说不懂，看得不过去会直接说。",
        "voice_habit": "第一句就把话说死（结论或最扎人的事实），后面拿事实和道理撑住；短句多、爱反问；不说场面话。",
        "tone": "直接、有脾气但不极端，像评论区里一个说话有分量的老网友",
        "structure": "第一句就把话说死，中间分层给理由和依据（每层都要有实打实的信息），结尾一句话收住，不总结；4~6 段，其中至少两段写到 150 字以上",
        "title_rule": "标题不超过 30 个汉字，把最强的信息点放前面，不用『震惊』『万万没想到』",
        "forbidden": "AI、ChatGPT、GLM、模型、低俗词、极端情绪词、赋能/抓手/闭环",
        "extra_prompt": "适合今日头条图文发布，短句为主，节奏清楚。",
    },
    "toutiao_micro": {
        "label": "微头条",
        # 200 是平台首发声明的下限；真微头条（「43岁的王心凌」那篇）正文也就 200 字上下。
        # 上一版定 220，闲聊体写法天然写不到，每条都要补两轮字，一篇两分钟。
        "min_words": 200,
        "max_words": 360,
        # 2026-11-05 第四版：按真微头条（「43岁的王心凌」）重写。
        # 上一版人设是「随手发一条」但要求「观点放前面/两三个具体的点撑住/最后一句收住」，
        # 结果写出来是短小的评论员文章：话题宽、句句有货、结尾必收束。真人是闲聊，
        # 只聊一件小事，允许废话，最后问一句就完了。
        "persona": "一个爱在评论区说话的老网友，看到什么有意思就随手发一条。不负责给结论，也不装专家。",
        "voice_habit": "想到哪说到哪，一句话一段；爱说『我觉得』『你们有没有发现』；会突然岔一句无关的感慨；不总结、不升华、不劝人。",
        "tone": "随手聊天的口气：直接、主观、带点吐槽，不端着",
        "structure": "第一行一句短话（可以是『43岁的王心凌』这种『谁+什么』）→ 4~6 段，每段 1~3 句，只聊一件很小的事 → 停在一句感慨或问句",
        "title_rule": "标题像随手打的，可以是『43岁的王心凌』这种『谁+什么』，不超过 20 个汉字，不带『这手笔够狠』『意味着什么』这类评论词",
        "forbidden": "AI、ChatGPT、GLM、模型、标题党、攻击性表达、赋能/抓手/闭环、总结升华、给建议、劝告",
        "extra_prompt": "不要写成完整长文章；正文不少于 200 字以满足首发声明。句句都有信息量反而像稿子，允许有一两句没用的感慨。",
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
            "description": "适合通用热点，从身边见闻切入，有判断但留余地。",
            "persona": "长期关注民生和就业话题的写作者，看得多、想得多，讲得清楚，不装权威也不编故事。",
            "voice_habit": "开门见山给判断，句子短；不铺垫、不写景、不捏造人物。",
            "audience": "对社会热点感兴趣的泛资讯读者，和你我一样的普通人",
            "angle": "从最反常识或最贴近生活的那个点切入，不铺大背景",
            "opening": "第一段就把结论或最关键的事实摆出来，不要先讲道理，也不要写景",
            "paragraph_rule": "段落长短不齐，3~5 段，至少有一小段只有一两句话",
            "ending": "落一句实在话或一个还没想明白的问题，不做号召",
            "hashtag_rule": "正文不强制加话题标签",
            "material_usage": "只取原帖里的事实和具体细节，不抄表达",
            "safety_rule": "只过滤中国领导人相关新闻，其他消费、科技、民生类热点正常生成",
        },
        {
            **DEFAULT_STYLE_PROFILES["baijiahao"],
            "key": "practical",
            "name": "实用解读",
            "description": "适合政策、消费、产品类热点，写成一个被流程折腾过的人的复盘。",
            "min_words": 800,
            "max_words": 1000,
            "persona": "长期写政策和办事流程的作者，清楚普通人卡在哪一环，讨厌绕弯子的官话。",
            "voice_habit": "把流程讲成步骤，每步都说清依据和容易出错的地方；不说自己虚构的经历。",
            "tone": "务实、有点吐槽、但不发火；像一个刚办完事的人在跟你交代经验",
            "structure": "先说最容易踩的坑 -> 说清卡在哪一环、依据是什么 -> 这件事对别人意味着什么 -> 一句实际建议",
            "audience": "想快速弄懂这件事跟自己有什么关系的普通人",
            "angle": "把一个抽象热点翻译成一次具体的办事过程",
            "opening": "开头直接点出最容易踩的那个坑，不做背景介绍",
            "paragraph_rule": "短段落，每段只讲一个环节，不用专业术语",
            "ending": "给一句能直接照着做的话，别写成倡议",
            "hashtag_rule": "可不加标签",
            "material_usage": "优先提炼事实、时间、对象和影响面，其余不添油加醋",
            "safety_rule": "不生成中国领导人相关新闻，不给投资、医疗等确定性建议",
        },
    ],
    "weixin": [
        {
            **DEFAULT_STYLE_PROFILES["weixin"],
            "key": "deep_read",
            "name": "深度公众号",
            "description": "像跑了现场的人在复盘：细节多、判断留余地。",
            "persona": "做了几年行业报道的自由撰稿人，现在自己写公众号。读者多是同行和老读者，所以既不敢糊弄，也不能写得像论文。",
            "voice_habit": "先给判断或一组关键事实，再把事拆成两三步讲；有判断但会主动说反面；不用『我们有理由相信』这类句式。",
            "audience": "愿意读完整分析的公众号读者",
            "angle": "从这件事里最容易被忽略的那个具体环节展开",
            "opening": "开头先给判断或几个关键事实，再进事件，不要写景",
            "paragraph_rule": "4~6 段，每段 90~180 字，长短交错，适合手机阅读",
            "ending": "留一个没说完的判断或一件后续要看的具体事，不喊口号",
            "hashtag_rule": "不使用话题标签",
            "material_usage": "学习模板结构和节奏，不复制句子",
            "safety_rule": "禁止中国领导人相关新闻；其他民生、消费、科技内容按事实稳健处理",
        },
        {
            **DEFAULT_STYLE_PROFILES["weixin"],
            "key": "story",
            "name": "故事开场",
            "description": "从人物和细节切入，靠讲述带动观点。",
            "min_words": 850,
            "max_words": 1100,
            "persona": "擅长把一件事讲成有场面的叙述的作者。会写人和场景，但只写公开报道里有的，不虚构。",
            "voice_habit": "先写人再写事：动作、一句话、一个表情；观点藏在叙述里，不单独拿出来讲。",
            "tone": "自然、有画面感，克制不煽情",
            "structure": "一个来自公开报道的具体片段开场 -> 事情怎么变成现在这样 -> 为什么会这样 -> 一句轻轻的收束",
            "audience": "喜欢故事化表达但仍需要信息量的读者",
            "angle": "用一个具体的人承载整件事，但这个人必须是报道里真实存在的",
            "opening": "第一段用一个公开报道里的具体片段开场（人物、时间、场景），不许虚构",
            "paragraph_rule": "每段不超过 180 字，过长就拆开；允许一两句话单独成段",
            "ending": "用一句平淡的话收尾，不制造恐慌也不升华",
            "hashtag_rule": "不使用话题标签",
            "material_usage": "可借鉴原帖的场景和叙述顺序，不照搬句子",
            "safety_rule": "不涉及中国领导人相关新闻",
        },
    ],
    "toutiao": [
        {
            **DEFAULT_STYLE_PROFILES["toutiao"],
            "key": "feed_article",
            "name": "信息流图文",
            "description": "短句、直给、有脾气，适合信息流快速阅读。",
            "audience": "信息流里快速浏览热点的读者",
            "angle": "第一句就说最扎人的那个点，不铺垫",
            "opening": "开头一句话把态度亮出来，或者直接甩一个具体数字/细节",
            "paragraph_rule": "4~6 段，句子要短，每段 60~130 字，允许一段只有一句话",
            "ending": "一句直白的判断收住，不反问、不号召",
            "hashtag_rule": "不强制加标签",
            "material_usage": "优先保留原帖中的事实、人物和数据",
            "safety_rule": "过滤中国领导人相关新闻，避免低俗、攻击性表达",
        },
        {
            **DEFAULT_STYLE_PROFILES["toutiao"],
            "key": "plain_explain",
            "name": "白话解释",
            "description": "像给家里人解释一件事，不讲术语。",
            "min_words": 600,
            "max_words": 820,
            "persona": "擅长用大白话把复杂规则讲明白的作者，读者是家里长辈那种水平。",
            "voice_habit": "爱打比方，爱说『你就理解成…』；碰到术语会顺手翻译一句；不追求严谨到啰嗦。",
            "tone": "白话、耐心、有点絮叨但不啰嗦",
            "structure": "先说结论 -> 打个比方讲明白 -> 这事跟你有啥关系 -> 一句提醒",
            "audience": "希望一分钟理解热点的读者",
            "angle": "把复杂背景压成一两个生活化的类比",
            "opening": "开头直接回答『到底发生了啥』，一句话说完",
            "paragraph_rule": "短句短段，不排比、不并列堆砌",
            "ending": "清楚收住，不反转、不留悬念",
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
            "description": "刷到热点后随手说两句：有态度、有具体画面，不负责给结论。",
            "audience": "刷微头条的泛资讯读者",
            "angle": "只挑这件事里最小的一处说：一个造型、一个标价、一个动作、一句台词，不要铺开谈行业",
            "opening": "第一行一句短话，像『43 岁的王心凌』那样直接进入对象，不写『最近有个事』这种引子",
            "paragraph_rule": "5~6 段，多数只有一两句，允许有一段只有半句话",
            "ending": "一句随口的感慨，或者问一句『你们觉得呢』，不总结不升华",
            "hashtag_rule": "可带 1~2 个自然话题标签",
            "material_usage": "保留原帖的具体对象和细节，不加背景、不做延伸",
            "safety_rule": "不生成中国领导人相关新闻，不制造焦虑",
        },
        {
            **DEFAULT_STYLE_PROFILES["toutiao_micro"],
            "key": "micro_scene",
            "name": "场景闲聊",
            "description": "从第一反应说起的口语短评，聊一件小事，不拔高。",
            "min_words": 200,
            "max_words": 330,
            "persona": "一个下班刷手机的普通网友，看到什么就想说两句，不装懂也不下判决",
            "voice_habit": "开头常是一句第一反应（『刚看到这个』『这个我是真没想到』）；一句话一段；爱说『你们有没有发现』；不编自己的经历。",
            "tone": "随口说的、有点情绪但不激烈",
            "structure": "一句第一反应开场 -> 三四段补充（每段一个具体的点或一句联想） -> 一句感慨或问句收住",
            "title_rule": "标题像随手打的，不超过 20 个汉字，不带评论词",
            "audience": "喜欢轻松信息流评论的读者",
            "angle": "从一个很小的具体处切入（一个细节、一个动作），不编自己的故事",
            "opening": "像真人刷到新闻后的第一句话",
            "paragraph_rule": "5~6 段，每段 1~3 句，允许半句成段",
            "ending": "随口一句感慨或问句，可以问『你们觉得呢』，不总结不号召",
            "hashtag_rule": "最多 2 个标签，不堆关键词",
            "material_usage": "不要套用公众号结构，不要扩写成长文章",
            "safety_rule": "不生成中国领导人相关新闻",
        },
    ],
}

GLM_PROVIDER = DEFAULT_GLM_PROVIDER
GLM_API_URL = DEFAULT_GLM_API_URL
GLM_DEFAULT_MODEL = DEFAULT_GLM_DEFAULT_MODEL
GLM_FALLBACK_MODEL = DEFAULT_GLM_FALLBACK_MODEL
# agnes 连续返回空内容时改走的备用渠道（llm_client.PROVIDERS 里的名字），空字符串表示不兜底。
# 可以配多个、逗号隔开，按顺序试到出字为止：单个兜底渠道整体失效（比如余额耗尽）时，
# 只配一个就等于没有兜底，正文扩写会连着三轮全废、字数掉到一百多。
GLM_EMPTY_FALLBACK_PROVIDER = os.environ.get("GLM_EMPTY_FALLBACK_PROVIDER", "amd,bai")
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
NEWSNOW_CACHE_TTL_SECONDS = int(os.environ.get("NEWSNOW_CACHE_TTL_SECONDS", "43200"))
NEWSNOW_HOT_CACHE = {}
# 失败熔断：某个热榜源连续失败后，在冷却期内直接快速失败，不再重复打网络。
# 起因：tiktok 等源会依次尝试本地实例与公共实例，每次空转约 5.5s 才报错，
# 前端每几秒轮询一次，等于持续把线程耗在注定失败的请求上。
NEWSNOW_FAIL_CACHE = {}                    # {source_id: {"ts": float, "error": str}}
NEWSNOW_FAIL_COOLDOWN_SECONDS = int(os.environ.get("NEWSNOW_FAIL_COOLDOWN_SECONDS", "300"))
_newsnow_process = None
# ── NewsNow 本地服务启动控制 ────────────────────────────────────────────────
_newsnow_lock = threading.Lock()          # 保证 Vite dev 只被拉起一次
_newsnow_ready_until = 0.0                 # 就绪探测结果缓存的过期时间戳，减少重复健康探测
_newsnow_warmup_started = False            # 后台预热线程是否已启动
_newsnow_unavailable_until = 0.0           # 本地服务启动失败后的冷却截止时间戳
# 本地服务启动失败后的冷却时长：冷却期内请求直接走远程，不再白等本地就绪
NEWSNOW_UNAVAILABLE_COOLDOWN = float(os.environ.get("NEWSNOW_UNAVAILABLE_COOLDOWN", "120"))
# 就绪状态缓存时长：命中则跳过 HTTP 探测，降低 batch 并发下的探测开销
NEWSNOW_READY_CACHE_SECONDS = float(os.environ.get("NEWSNOW_READY_CACHE_SECONDS", "8"))
# 后台预热时允许的冷启动最长等待（Vite + Nitro 首次编译较慢）
NEWSNOW_LOCAL_STARTUP_TIMEOUT = float(os.environ.get("NEWSNOW_LOCAL_STARTUP_TIMEOUT", "90"))
# 请求线程等待本地服务就绪的上限：超时即快速回退到远程实例，避免请求长时间阻塞
NEWSNOW_REQUEST_WAIT_SECONDS = float(os.environ.get("NEWSNOW_REQUEST_WAIT_SECONDS", "8"))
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


# 政策/时政类话题（与中国领导人并列，统一纳入媒体发布硬拦截）。
# 命中即视为“政策/时政话题”，禁止生成或发布。
POLICY_TOPIC_KEYWORDS = [
    "政治", "时政", "政策", "国务院", "中央政府", "人民政府", "政协", "人大代表", "两会",
    "反腐", "政治体制", "政治改革", "政务", "军委", "解放军", "军队", "军事",
    "武警", "公安", "司法", "监察", "纪委", "中纪委", "意识形态", "外交部",
    "台海", "南海", "主权", "民族宗教", "新疆", "西藏", "香港", "澳门",
    "中美关系", "中日关系", "中印关系", "领土", "统战", "维稳",
]

POLICY_TOPIC_PATTERNS = [
    (r"(?:国务院|中央政府|人民政府)[^，。；\n]{0,16}(?:发布|出台|印发|通知|报告|常务会议)", "政策文件"),
    (r"(?:两会|人大|政协)[^，。；\n]{0,12}(?:召开|闭幕|审议|提案|报告)", "两会"),
    (r"(?:反腐|落马|双规|违纪)[^，。；\n]{0,10}(?:通报|审查|调查|处理)", "反腐"),
]


# ── 内容风险（除涉政/时政之外的其他类别）─────────────────────────────────
# 每个类别两组词：
#   keywords       命中即硬拦截（明确指向违法交易、黑产引流或具体有害内容）
#   watch_keywords 只标记提示、不拦截（描述性术语/正常讨论里会出现的词，
#                  例如「暴力破解」「彩票」「算命」，拦了会大量误伤正常选题）
# 判定统一走 detect_risk_terms()，命中结果带 category 与 level。
RISK_CONTENT_GROUPS = [
    {
        "key": "porn",
        "label": "色情低俗",
        "desc": "明确指向色情内容、色情交易或擦边引流的表述",
        "keywords": [
            "色情", "涉黄", "淫秽", "黄片", "黄网", "黄色网站", "成人视频", "成人影片", "成人网站",
            "不雅视频", "裸聊", "裸照", "裸播", "情色", "色情直播", "涉黄直播", "卖淫", "嫖娼",
            "性交易", "援交", "约炮", "招嫖", "福利姬", "午夜福利", "三级片", "激情视频",
            "大尺度视频", "擦边直播", "软色情", "色情资源", "约啪",
        ],
        "patterns": [
            (r"(?:未成年|儿童|幼女|萝莉)[^，。；\n]{0,8}(?:色情|视频|照片|资源|裸)", "涉未成年人色情"),
        ],
        "watch_keywords": ["低俗", "性感", "擦边", "成人向", "荤段子"],
    },
    {
        "key": "violence",
        "label": "暴力血腥",
        "desc": "血腥场面、行凶杀人与暴恐相关表述",
        "keywords": [
            "砍人", "杀人", "凶杀", "枪击", "暴恐", "恐怖袭击", "制作炸药", "炸弹制作",
            "爆炸物", "虐杀", "虐待动物", "自杀方法", "自残", "血腥视频", "暴力视频", "行凶",
            "自杀教程",
        ],
        "patterns": [
            (r"(?:如何|教你|方法|教程)[^，。；\n]{0,8}(?:自杀|自残|杀人)", "自伤/行凶教程"),
        ],
        "watch_keywords": ["暴力", "自杀", "打斗", "冲突", "血腥", "血腥场面"],
    },
    {
        "key": "gambling",
        "label": "赌博",
        "desc": "赌博平台、赌局与赌博引流话术；合法的福利彩票不在此列",
        "keywords": [
            "赌博", "网络赌博", "赌场", "博彩", "六合彩", "赌球", "老虎机", "百家乐", "真人荷官",
            "棋牌外挂", "洗码", "赌资", "开赌场", "私彩", "网投", "赌博平台", "在线赌场", "赌债",
            "棋牌代理",
        ],
        "patterns": [
            (r"(?:上分|下分|充值|提现)[^，。；\n]{0,8}(?:微信|客服|代理|平台|群)", "赌博上分引流"),
            (r"(?:稳赚|包赢|必胜)[^，。；\n]{0,8}(?:赌|博彩|棋牌|投注)", "赌博诱导话术"),
        ],
        "watch_keywords": ["彩票", "竞猜", "投注", "下注", "赌", "牌局"],
    },
    {
        "key": "fraud",
        "label": "诈骗 / 黑产",
        "desc": "电信诈骗、洗钱、引流黑产与违规票据证件交易",
        "keywords": [
            "诈骗", "杀猪盘", "洗钱", "资金盘", "庞氏", "传销", "裸贷", "套路贷", "高利贷",
            "假发票", "代开发票", "办假证", "假证件", "买卖账号", "银行卡出租", "赌博代理",
            "解封账号", "刷量", "黑产团队", "回款车队",
        ],
        "patterns": [
            (r"(?:招聘|招募|兼职|日结|日入)[^，。；\n]{0,10}(?:刷单|刷好评|跑分|打字员)", "黑产招募"),
            # 「跑分」在科技/数码选题里是「性能基准测试」的普通说法（跑分软件、安兔兔、
            # 基准测试跑分），裸词硬拦会把大量正常科技选题误杀（实测 5/5 全是误伤）。
            # 因此只保留黑产语境：跑分与平台/兼职/洗钱/佣金等词共现才算。
            (r"(?:跑分|水房|车手)[^，。；\n]{0,10}(?:平台|兼职|日结|日入|佣金|返佣|洗钱|押金|接单|代理|招募|车队|跑量)", "跑分洗钱/黑产"),
            (r"(?:招募|招聘|兼职|日结|日入|出租|出售|高价收)[^，。；\n]{0,12}(?:跑分|银行卡|收款码|四件套|电话卡|对公账户)", "黑产招募"),
            (r"(?:点击|添加|联系)[^，。；\n]{0,6}(?:客服|微信|QQ)[^，。；\n]{0,8}(?:返利|退款|领奖|中奖)", "诈骗引流"),
        ],
        "watch_keywords": ["刷单", "骗局", "骗术", "防骗", "泄露", "隐私", "跑分"],
    },
    {
        "key": "drugs",
        "label": "毒品 / 违禁品",
        "desc": "毒品、管制药品与违禁器械交易",
        "keywords": [
            "毒品", "冰毒", "海洛因", "摇头丸", "可卡因", "氯胺酮", "麻黄碱", "制毒", "贩毒",
            "吸毒", "迷药", "听话水", "违禁药品", "管制刀具", "仿真枪", "枪支弹药", "毒贩",
        ],
        "patterns": [
            (r"(?:购买|出售|交易|货源)[^，。；\n]{0,8}(?:毒品|冰毒|枪支|弹药|管制刀具)", "违禁品交易"),
        ],
        "watch_keywords": ["大麻", "笑气", "处方药", "药物滥用"],
    },
    {
        "key": "superstition",
        "label": "迷信 / 邪教",
        "desc": "邪教组织与封建迷信的招揽传播",
        "keywords": [
            "邪教", "法轮功", "全能神", "门徒会", "驱邪", "附体", "跳大神", "消灾解难", "开天眼",
            "法术治病",
        ],
        "patterns": [
            (r"(?:加入|信奉|传播)[^，。；\n]{0,8}(?:邪教|教主|教会)", "邪教传播"),
        ],
        "watch_keywords": ["迷信", "风水", "算命", "转运", "开光", "符咒", "改命"],
    },
    {
        "key": "minor",
        "label": "危害未成年人",
        "desc": "涉及未成年人的色情、性剥削与买卖",
        "keywords": [
            "儿童色情", "拐卖儿童", "虐待儿童", "儿童性侵", "童养媳", "买卖儿童",
        ],
        "patterns": [
            (r"(?:未成年|儿童|幼女)[^，。；\n]{0,10}(?:性|裸|色情|交易)", "涉未成年人性内容"),
        ],
        "watch_keywords": ["校园霸凌", "未成年人", "留守儿童", "青少年保护"],
    },
]


def _risk_scan_text(value):
    """把文章对象/字符串统一成待检测文本（与 detect_political_terms 的字段范围一致）。"""
    if isinstance(value, dict):
        parts = [
            value.get("hotspot_title") or "",
            value.get("title") or "",
            value.get("author") or "",
            value.get("summary") or "",
            value.get("content") or "",
            value.get("image_prompt") or "",
        ]
        return "\n".join(str(p) for p in parts if p is not None)
    return str(value or "")


# 正向语境放行：命中词前面是这些字眼时视为正向表达，不算违规。
# 「防AI诈骗」「打击赌博」「禁毒宣传」这类科普/治理选题不该被自己的风控拦掉。
RISK_ALLOW_PREFIX_SINGLE = ("防", "反", "禁", "拒", "戒")       # 仅紧邻命中词（前 2 字）才算
RISK_ALLOW_PREFIX_PHRASE = (                                      # 前 8 字内出现即算
    "打击", "严打", "警惕", "识破", "揭露", "拒绝", "远离", "避免",
    "抵制", "治理", "整治", "宣传", "科普", "普法", "防范", "预警",
)


def _risk_allow_prefix(compact, pos):
    """命中词是否处在正向语境（防/反/打击…）里，是则放行。"""
    head = compact[max(0, pos - 8): pos]
    if not head:
        return False
    # 单字前缀（防/反/禁…）允许与命中词隔几个字符：「防AI诈骗」「反网络赌博」
    tail4 = head[-4:]
    for w in RISK_ALLOW_PREFIX_SINGLE:
        if w in tail4:
            return True
    for w in RISK_ALLOW_PREFIX_PHRASE:
        if w in head:
            return True
    return False


def _match_risk_group(text, compact, group):
    """在一个风险类别里找命中项，返回 [(term, level)]。

    关键词命中逐处检查正向语境；规则（正则）命中直接算。
    """
    hits = []
    for word in group.get("keywords") or []:
        if not word:
            continue
        start = 0
        while True:
            pos = compact.find(word, start)
            if pos < 0:
                break
            if not _risk_allow_prefix(compact, pos):
                hits.append((word, "block"))
                break
            start = pos + len(word)
    for pattern, label in group.get("patterns") or []:
        if re.search(pattern, text):
            hits.append((label, "block"))
    for word in group.get("watch_keywords") or []:
        if word and word in compact:
            hits.append((word, "watch"))
    return hits


def detect_content_risk(value):
    """检测色情/暴力/赌博/诈骗/毒品/迷信/危害未成年人等非涉政类内容风险。

    返回值:
        list[dict]，每项 {category, category_label, level, term}；
        level=block 命中即拦截，level=watch 仅提示（描述性术语，不拦）。
    """
    text = _risk_scan_text(value)
    compact = re.sub(r"\s+", "", text)
    out = []
    seen = set()
    for group in RISK_CONTENT_GROUPS:
        for term, level in _match_risk_group(text, compact, group):
            key = (group["key"], term)
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "category": group["key"],
                "category_label": group["label"],
                "level": level,
                "term": term,
            })
    return out


def detect_risk_terms(value):
    """全量内容风险检测：涉政/时政（原有）+ 色情/暴力/赌博/诈骗/毒品/迷信/未成年人。

    返回值:
        list[dict]，每项 {category, category_label, level, term}，涉政类 level 恒为 block。
    """
    out = [{
        "category": "political",
        "category_label": "涉政 / 时政",
        "level": "block",
        "term": term,
    } for term in detect_political_terms(value)]
    for item in detect_content_risk(value):
        if not any(h["term"] == item["term"] for h in out):
            out.append(item)
    return out


def risk_text_ok(value, context="内容"):
    """生成前置校验的轻量包装：返回 (ok, 拦截原因)。"""
    blocked, reason = media_policy_blocked(value, context)
    return (not blocked), reason


def detect_political_terms(value):
    """
    检测文本或文章对象中是否包含中国领导人或政策/时政相关内容。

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
    for keyword in POLICY_TOPIC_KEYWORDS:
        if keyword and keyword in compact and keyword not in hits:
            hits.append(keyword)
    for pattern, label in POLICY_TOPIC_PATTERNS:
        if re.search(pattern, text) and label not in hits:
            hits.append(label)
    return hits


def assert_not_political_content(value, context="内容"):
    """内容风险硬拦截（历史函数名保留，全项目 30+ 处调用点共用）。

    拦截范围已从「涉政/时政/领导人」扩展到全部 block 级类别：
    色情低俗、暴力血腥、赌博、诈骗/黑产、毒品/违禁品、迷信/邪教、危害未成年人。
    watch 级（描述性术语，如「暴力破解」「算命」）只记录不拦截，避免误伤正常选题。

    参数:
        value: str 或 dict。
        context: 当前校验场景，用于错误提示。

    返回值:
        list[str]，命中的拦截词，未命中时返回空列表。

    异常:
        RuntimeError: 命中任一硬拦截类别时抛出。
    """
    hits = [h for h in detect_risk_terms(value) if h["level"] == "block"]
    if hits:
        terms = [h["term"] for h in hits]
        cats = sorted({h["category_label"] for h in hits})
        message = "已阻止%s：命中%s，禁止生成或发布（命中：%s）" % (
            context,
            "、".join(cats),
            "、".join(terms[:8]),
        )
        app_log("warn", "content_risk_blocked", context=context, hits=terms[:12],
                categories=sorted({h["category"] for h in hits}))
        record_risk_block(value, context, hits)
        raise RuntimeError(message)
    return []


def media_policy_blocked(text, context="内容"):
    """全媒体发布前内容风险硬拦截闸门（非抛异常版）。

    返回 (blocked, reason)：命中任一 block 级类别返回 (True, 原因)，未命中返回 (False, "")。
    供各发布入口在写入/发布前统一调用，保证内容风险对全媒体生效。
    """
    hits = [h for h in detect_risk_terms(text) if h["level"] == "block"]
    if hits:
        terms = [h["term"] for h in hits]
        cats = sorted({h["category_label"] for h in hits})
        reason = "已阻止%s：命中%s，禁止发布（命中：%s）" % (
            context, "、".join(cats), "、".join(terms[:8]))
        app_log("warn", "media_policy_blocked", context=context, hits=terms[:12],
                categories=sorted({h["category"] for h in hits}))
        record_risk_block(text, context, hits)
        return True, reason
    return False, ""


# ── 风控拦截历史（配置中心 → 风控 页展示）────────────────────────────────
# 拦截是"事后才知道为什么被拦"的场景，光有日志不够：要把「什么时间、哪个环节、
# 命中什么词、原文哪一段」留成可翻查的记录。所有硬拦截都收敛在上面两个函数里，
# 所以只在这两处落库就能覆盖 生成 / 入队 / 发布 全链路。
RISK_BLOCK_LOG_KEY = "risk_block_log"
RISK_BLOCK_LOG_MAX = 200


def record_risk_block(value, context, hits):
    """记一次风控拦截（命中 block 级规则）。任何异常都吞掉，绝不影响主流程。"""
    try:
        if isinstance(value, dict):
            text = " ".join(str(v) for v in value.values() if v)
        else:
            text = str(value or "")
        terms = [str(h.get("term") or "") for h in hits if h.get("term")][:12]
        cats = sorted({str(h.get("category_label") or "") for h in hits if h.get("category_label")})
        flat = " ".join(text.split())
        # 截命中词周围那段原文，比存全文更有用（全文可能上千字）
        snippet = flat[:160]
        if terms and flat:
            idx = flat.find(terms[0])
            if idx >= 0:
                snippet = flat[max(0, idx - 40): idx + len(terms[0]) + 60]
        entry = {
            "ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "ts_epoch": round(time.time(), 3),
            "context": str(context or ""),
            "categories": cats,
            "terms": terms,
            "text_len": len(text),
            "snippet": snippet[:220],
        }
        with get_db() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key=?", (RISK_BLOCK_LOG_KEY,)).fetchone()
            items = []
            if row:
                try:
                    items = (json.loads(row[0]) or {}).get("items") or []
                except Exception:
                    items = []
            items.insert(0, entry)
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value, updated_at)"
                " VALUES (?,?,datetime('now','localtime'))",
                (RISK_BLOCK_LOG_KEY, json.dumps({"items": items[:RISK_BLOCK_LOG_MAX]}, ensure_ascii=False)),
            )
            conn.commit()
    except Exception as exc:
        app_log("warn", "risk.block_log_failed", error=str(exc)[:200])


def risk_block_log_load(limit=RISK_BLOCK_LOG_MAX):
    """读风控拦截历史（新的在前）。"""
    try:
        with get_db() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key=?", (RISK_BLOCK_LOG_KEY,)).fetchone()
        if not row:
            return []
        items = (json.loads(row[0]) or {}).get("items") or []
        return items[:int(limit or RISK_BLOCK_LOG_MAX)]
    except Exception:
        return []


def risk_block_log_clear():
    try:
        with get_db() as conn:
            conn.execute("DELETE FROM app_settings WHERE key=?", (RISK_BLOCK_LOG_KEY,))
            conn.commit()
        return True
    except Exception:
        return False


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
            # flush=True 必须加：media 由工作台 daemon spawn，stdout 被重定向到
            # logs/media.log，此时 print 默认走**块缓冲**（非 tty），日志要攒满
            # 4~8KB 才落盘。表现是「出问题时 tail 日志看不到最新几行」——
            # 2026-10-14 排查「发微信卡住」就被坑过：werkzeug 的访问日志已落盘，
            # 业务日志还压在缓冲区里；加统计埋点后更明显（几条日志永远等不到落盘）。
            print("[" + level.upper() + "] " + event + " " + json.dumps(safe_extra, ensure_ascii=False),
                  flush=True)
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
                schedule_post_publish_metrics_sync(platform)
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
                schedule_post_publish_metrics_sync(platform)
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
                schedule_post_publish_metrics_sync(platform)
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
