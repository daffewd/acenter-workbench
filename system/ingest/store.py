# -*- coding: utf-8 -*-
"""Ingest 存储层：SQLite（WAL）+ FTS5 全文索引。

表：
- items            归一化后的条目（原文只存标题/摘要/必要正文片段）
- items_fts        全文索引（rowid = items.id）
- clusters         同事件聚合视图
- subscriptions    主题订阅（阈值 / 每日上限 / 渠道）
- connector_state  每个连接器最近成功/失败/连续失败
- runs             每次采集运行记录
"""
import json
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "ingest.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS items(
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    raw_id        TEXT NOT NULL UNIQUE,
    source        TEXT NOT NULL,
    source_type   TEXT NOT NULL DEFAULT '',
    url           TEXT NOT NULL DEFAULT '',
    url_key       TEXT NOT NULL DEFAULT '',
    title         TEXT NOT NULL,
    summary       TEXT NOT NULL DEFAULT '',
    content       TEXT NOT NULL DEFAULT '',
    author        TEXT NOT NULL DEFAULT '',
    published_at  TEXT NOT NULL DEFAULT '',
    published_ok  INTEGER NOT NULL DEFAULT 0,
    fetched_at    TEXT NOT NULL DEFAULT '',
    lang          TEXT NOT NULL DEFAULT '',
    region        TEXT NOT NULL DEFAULT '',
    topics        TEXT NOT NULL DEFAULT '[]',
    entities      TEXT NOT NULL DEFAULT '[]',
    cluster_id    TEXT NOT NULL DEFAULT '',
    credibility   REAL NOT NULL DEFAULT 0.6,
    license       TEXT NOT NULL DEFAULT '',
    relevance     REAL NOT NULL DEFAULT 0,
    topic_match   REAL NOT NULL DEFAULT 0,
    trust         REAL NOT NULL DEFAULT 0,
    recency       REAL NOT NULL DEFAULT 0,
    actionability REAL NOT NULL DEFAULT 0,
    novelty       REAL NOT NULL DEFAULT 0,
    title_norm    TEXT NOT NULL DEFAULT '',
    simhash       INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_items_pub ON items(published_at DESC);
CREATE INDEX IF NOT EXISTS idx_items_cluster ON items(cluster_id);
CREATE INDEX IF NOT EXISTS idx_items_source ON items(source);
CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
    title, summary, content, topics, tokens, tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS clusters(
    cluster_id    TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    title_norm    TEXT NOT NULL DEFAULT '',
    simhash       INTEGER NOT NULL DEFAULT 0,
    topics        TEXT NOT NULL DEFAULT '[]',
    sources       TEXT NOT NULL DEFAULT '[]',
    item_count    INTEGER NOT NULL DEFAULT 0,
    relevance_max REAL NOT NULL DEFAULT 0,
    first_at      TEXT NOT NULL DEFAULT '',
    last_at       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_clusters_last ON clusters(last_at DESC);

CREATE TABLE IF NOT EXISTS subscriptions(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    topics      TEXT NOT NULL DEFAULT '[]',
    keywords    TEXT NOT NULL DEFAULT '',
    min_score   REAL NOT NULL DEFAULT 0.6,
    max_per_day INTEGER NOT NULL DEFAULT 12,
    channel     TEXT NOT NULL DEFAULT 'desktop',
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS connector_state(
    source           TEXT PRIMARY KEY,
    last_ok_at       TEXT NOT NULL DEFAULT '',
    last_fail_at     TEXT NOT NULL DEFAULT '',
    last_error       TEXT NOT NULL DEFAULT '',
    consecutive_fails INTEGER NOT NULL DEFAULT 0,
    last_added       INTEGER NOT NULL DEFAULT 0,
    last_ms          INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS runs(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    trigger     TEXT NOT NULL DEFAULT 'manual',
    sources     TEXT NOT NULL DEFAULT '',
    added       INTEGER NOT NULL DEFAULT 0,
    skipped     INTEGER NOT NULL DEFAULT 0,
    clusters    INTEGER NOT NULL DEFAULT 0,
    errors      TEXT NOT NULL DEFAULT '',
    ms          INTEGER NOT NULL DEFAULT 0
);
"""


def now_iso():
    return datetime.now(TZ).isoformat(timespec="seconds")


def connect():
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db():
    with connect() as conn:
        conn.executescript(SCHEMA)
    return DB_PATH


def _json(value):
    return json.dumps(value, ensure_ascii=False)


def _i64(value):
    """把 64 位无符号数转成 SQLite 可存的有符号整数（SimHash 会用到最高位）。"""
    v = int(value or 0) & 0xFFFFFFFFFFFFFFFF
    return v - (1 << 64) if v >= (1 << 63) else v


_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fa5]+")


def _fts_tokens(text):
    """FTS 索引词元：英文按词、中文按单字 + 2 字滑窗。

    unicode61 不会切中文，整句会变成一个词元，导致「香港」搜不到；
    这里预切词元写进 tokens 列，查询时用同一套切分。
    """
    out = []
    for chunk in _TOKEN_RE.findall((text or "").lower()):
        if re.fullmatch(r"[a-z0-9]+", chunk):
            if len(chunk) > 1:
                out.append(chunk)
        else:
            out.append(chunk)
            out.extend(chunk[i:i + 2] for i in range(len(chunk) - 1))
    return " ".join(out)


def _loads(value, default):
    try:
        out = json.loads(value or "")
        return out if isinstance(out, type(default)) else default
    except Exception:                                          # noqa: BLE001
        return default


# ---------------------------------------------------------------- items
def save_item(item):
    """写入条目；raw_id 重复返回 None。返回 (id, fts 是否写入)。"""
    with connect() as conn:
        cur = conn.execute(
            """INSERT OR IGNORE INTO items(
                raw_id, source, source_type, url, url_key, title, summary, content,
                author, published_at, published_ok, fetched_at, lang, region,
                topics, entities, cluster_id, credibility, license, relevance,
                topic_match, trust, recency, actionability, novelty,
                title_norm, simhash, created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (item["raw_id"], item["source"], item.get("source_type", ""),
             item.get("url", ""), item.get("url_key", ""), item["title"],
             item.get("summary", ""), item.get("content", ""),
             item.get("author", ""), item.get("published_at", ""),
             1 if item.get("published_ok") else 0, item.get("fetched_at", ""),
             item.get("lang", ""), item.get("region", ""),
             _json(item.get("topics") or []), _json(item.get("entities") or []),
             item.get("cluster_id", ""), float(item.get("credibility") or 0.6),
             item.get("license", ""), float(item.get("relevance") or 0),
             float(item.get("topic_match") or 0), float(item.get("trust") or 0),
             float(item.get("recency") or 0), float(item.get("actionability") or 0),
             float(item.get("novelty") or 0), item.get("title_norm", ""),
             _i64(item.get("simhash")), now_iso()))
        if cur.rowcount == 0:
            return None
        rid = cur.lastrowid
        conn.execute(
            "INSERT INTO items_fts(rowid, title, summary, content, topics, tokens) "
            "VALUES(?,?,?,?,?,?)",
            (rid, item["title"], item.get("summary", ""),
             item.get("content", ""), " ".join(item.get("topics") or []),
             _fts_tokens(" ".join([item["title"], item.get("summary", ""),
                                   item.get("content", "")]))))
        return rid


def exists_raw_id(raw_id):
    with connect() as conn:
        return conn.execute("SELECT 1 FROM items WHERE raw_id=?",
                            (raw_id,)).fetchone() is not None


def recent_clusters(hours=72):
    since = (datetime.now(TZ) - timedelta(hours=hours)).isoformat(timespec="seconds")
    with connect() as conn:
        rows = conn.execute(
            "SELECT cluster_id, title, title_norm, simhash, topics, sources, "
            "item_count, relevance_max, first_at, last_at FROM clusters "
            "WHERE last_at >= ? ORDER BY last_at DESC LIMIT 1000", (since,))
        return [dict(r) for r in rows.fetchall()]


def insert_cluster(cluster_id, title, title_norm, simhash_v, topics, source, at):
    with connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO clusters(cluster_id,title,title_norm,simhash,"
            "topics,sources,item_count,relevance_max,first_at,last_at) "
            "VALUES(?,?,?,?,?,?,0,0,?,?)",
            (cluster_id, title, title_norm, _i64(simhash_v),
             _json(topics), _json([source]), at, at))


def update_cluster(cluster_id, topics, source, relevance, at):
    with connect() as conn:
        row = conn.execute(
            "SELECT topics, sources, item_count, relevance_max FROM clusters "
            "WHERE cluster_id=?", (cluster_id,)).fetchone()
        if not row:
            return
        old_topics = _loads(row["topics"], [])
        merged_topics = list(dict.fromkeys(old_topics + list(topics)))[:6]
        old_sources = _loads(row["sources"], [])
        if source not in old_sources:
            old_sources.append(source)
        conn.execute(
            "UPDATE clusters SET topics=?, sources=?, item_count=item_count+1, "
            "relevance_max=MAX(relevance_max, ?), last_at=? WHERE cluster_id=?",
            (_json(merged_topics), _json(old_sources[:12]), float(relevance),
             at, cluster_id))


def list_items(topic="", source="", q="", hours=0, limit=30, offset=0):
    limit = max(1, min(200, int(limit or 30)))
    offset = max(0, int(offset or 0))
    clauses = ["1=1"]
    args = []
    if topic:
        clauses.append("topics LIKE ?")
        args.append("%%%s%%" % topic)
    if source:
        clauses.append("(source=? OR source LIKE ?)")
        args.extend([source, "%s:%%" % source])
    if hours:
        since = (datetime.now(TZ) - timedelta(hours=int(hours))).isoformat(timespec="seconds")
        clauses.append("published_at >= ?")
        args.append(since)
    if q:
        clauses.append("(title LIKE ? OR summary LIKE ?)")
        args.extend(["%{}%".format(q), "%{}%".format(q)])
    sql = ("SELECT * FROM items WHERE " + " AND ".join(clauses) +
           " ORDER BY relevance DESC, published_at DESC LIMIT ? OFFSET ?")
    args.extend([limit, offset])
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        total = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    for r in rows:
        r["topics"] = _loads(r.get("topics"), [])
        r["entities"] = _loads(r.get("entities"), [])
        r.pop("simhash", None)
    return {"items": rows, "total": total, "limit": limit, "offset": offset}


def search_items(q, limit=30):
    """全文检索：中文按 2 字滑窗切词后 OR 匹配 tokens 列。

    单字/无词元时退回 LIKE，避免用户输入被 FTS 语法误伤。
    """
    limit = max(1, min(100, int(limit or 30)))
    terms = _fts_tokens(q).split()
    if not terms:
        return {"items": [], "error": "查询为空"}
    if len(terms) == 1 and len(terms[0]) == 1:
        return list_items(q=q, limit=limit)
    match = " OR ".join('"%s"' % t.replace('"', '') for t in terms[:12])
    with connect() as conn:
        try:
            rows = conn.execute(
                "SELECT i.* FROM items_fts f JOIN items i ON i.id=f.rowid "
                "WHERE items_fts MATCH ? ORDER BY rank LIMIT ?",
                (match, limit)).fetchall()
        except sqlite3.OperationalError:
            return list_items(q=q, limit=limit)
    out = []
    for r in rows:
        d = dict(r)
        d["topics"] = _loads(d.get("topics"), [])
        d["entities"] = _loads(d.get("entities"), [])
        d.pop("simhash", None)
        out.append(d)
    return {"items": out, "query": q, "tokens": terms[:12]}


def digest(hours=24, limit=12, min_score=0.0):
    """情报摘要：按 cluster 聚合并只取每簇最高分的一条。

    返回每条带 why（来源/时间/主题/可行动性）——对应方案里的
    「来源、时间、与我何干、建议动作」。
    """
    since = (datetime.now(TZ) - timedelta(hours=int(hours or 24))).isoformat(timespec="seconds")
    with connect() as conn:
        clusters = [dict(r) for r in conn.execute(
            "SELECT * FROM clusters WHERE last_at >= ? ORDER BY relevance_max DESC LIMIT ?",
            (since, max(1, min(100, int(limit or 12)) + 20))).fetchall()]
        result = []
        for c in clusters:
            if float(c["relevance_max"] or 0) < float(min_score or 0):
                continue
            best = conn.execute(
                "SELECT * FROM items WHERE cluster_id=? ORDER BY relevance DESC LIMIT 1",
                (c["cluster_id"],)).fetchone()
            if not best:
                continue
            item = dict(best)
            item["topics"] = _loads(item.get("topics"), [])
            item.pop("simhash", None)
            result.append({
                "cluster_id": c["cluster_id"],
                "title": c["title"],
                "score": round(float(c["relevance_max"] or 0), 3),
                "item_count": c["item_count"],
                "sources": _loads(c["sources"], []),
                "topics": _loads(c["topics"], []),
                "first_at": c["first_at"],
                "last_at": c["last_at"],
                "best": item,
                "why": _why(c, item),
            })
            if len(result) >= int(limit or 12):
                break
    return {"hours": int(hours or 24), "count": len(result), "items": result}


def _why(cluster, item):
    """生成可解释的一句话：来源、时间、相关主题、建议动作。"""
    topics = _loads(cluster.get("topics"), [])
    sources = _loads(cluster.get("sources"), [])
    parts = []
    if sources:
        parts.append("来源 %s" % "、".join(sources[:3]))
    if topics:
        parts.append("主题 %s" % "、".join(topics))
    if float(item.get("actionability") or 0) >= 0.85:
        parts.append("含截止/报名等可行动信号，建议今日处理")
    elif float(item.get("recency") or 0) >= 0.85:
        parts.append("新近发布，建议浏览")
    else:
        parts.append("常规跟踪")
    return "；".join(parts)


def list_clusters(hours=24, limit=20, min_score=0.0):
    """聚类列表（含每簇前 3 条代表条目），供前端和 Agent 摘要使用。"""
    since = (datetime.now(TZ) - timedelta(hours=int(hours or 24))).isoformat(timespec="seconds")
    with connect() as conn:
        cap = max(1, min(100, int(limit or 20)))
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM clusters WHERE last_at >= ? AND relevance_max >= ? "
            "ORDER BY relevance_max DESC LIMIT ?",
            (since, float(min_score or 0), cap)).fetchall()]
        out = []
        for c in rows:
            reps = conn.execute(
                "SELECT id,title,url,source,source_type,published_at,relevance,"
                "topics,summary FROM items WHERE cluster_id=? "
                "ORDER BY relevance DESC LIMIT 3", (c["cluster_id"],)).fetchall()
            c["topics"] = _loads(c.get("topics"), [])
            c["sources"] = _loads(c.get("sources"), [])
            c["items"] = []
            for r in reps:
                d = dict(r)
                d["topics"] = _loads(d.get("topics"), [])
                c["items"].append(d)
            out.append(c)
        return {"hours": None, "count": len(out), "items": out}


def stats():
    today = datetime.now(TZ).date().isoformat()
    with connect() as conn:
        total = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        today_n = conn.execute("SELECT COUNT(*) FROM items WHERE fetched_at LIKE ?",
                               (today + "%",)).fetchone()[0]
        clusters = conn.execute("SELECT COUNT(*) FROM clusters").fetchone()[0]
        sources = [r[0] for r in conn.execute(
            "SELECT DISTINCT source FROM items ORDER BY source").fetchall()]
        top = conn.execute(
            "SELECT cluster_id,title,relevance_max,item_count,topics,last_at "
            "FROM clusters ORDER BY relevance_max DESC LIMIT 5").fetchall()
    return {"items_total": total, "items_today": today_n,
            "clusters": clusters, "sources": sources,
            "top_clusters": [dict(r) for r in top]}


# ---------------------------------------------------------------- 订阅
def subscriptions():
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM subscriptions ORDER BY id").fetchall()]
    for r in rows:
        r["topics"] = _loads(r.get("topics"), [])
        r["enabled"] = bool(r.get("enabled"))
    return rows


def add_subscription(name, topics, keywords="", min_score=0.6,
                     max_per_day=12, channel="desktop"):
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO subscriptions(name,topics,keywords,min_score,max_per_day,"
            "channel,enabled,created_at) VALUES(?,?,?,?,?,?,1,?)",
            (name, _json(topics or []), keywords or "", float(min_score),
             int(max_per_day), channel, now_iso()))
        return cur.lastrowid


def set_subscription_enabled(sid, enabled):
    with connect() as conn:
        conn.execute("UPDATE subscriptions SET enabled=? WHERE id=?",
                     (1 if enabled else 0, int(sid)))


def delete_subscription(sid):
    with connect() as conn:
        conn.execute("DELETE FROM subscriptions WHERE id=?", (int(sid),))


def active_topic_filter():
    """所有启用订阅的主题并集；没有订阅返回空列表（= 不限主题）。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT topics FROM subscriptions WHERE enabled=1").fetchall()
    topics = []
    for r in rows:
        for t in _loads(r["topics"], []):
            if t not in topics:
                topics.append(t)
    return topics


# ---------------------------------------------------------------- 连接器状态 / 运行
def connector_states():
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM connector_state").fetchall()]


def set_connector_ok(source, added, ms):
    with connect() as conn:
        conn.execute(
            "INSERT INTO connector_state(source,last_ok_at,last_added,last_ms,"
            "consecutive_fails,last_error) VALUES(?,?,?,?,0,'') "
            "ON CONFLICT(source) DO UPDATE SET last_ok_at=excluded.last_ok_at, "
            "last_added=excluded.last_added, last_ms=excluded.last_ms, "
            "consecutive_fails=0, last_error=''",
            (source, now_iso(), int(added), int(ms)))


def set_connector_fail(source, error, ms):
    with connect() as conn:
        conn.execute(
            "INSERT INTO connector_state(source,last_fail_at,last_error,"
            "consecutive_fails,last_ms) VALUES(?,?,?,1,?) "
            "ON CONFLICT(source) DO UPDATE SET last_fail_at=excluded.last_fail_at, "
            "last_error=excluded.last_error, "
            "consecutive_fails=connector_state.consecutive_fails+1, last_ms=excluded.last_ms",
            (source, now_iso(), str(error)[:300], int(ms)))


def log_run(trigger, sources, added, skipped, clusters, errors, ms):
    started = now_iso()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO runs(started_at,finished_at,trigger,sources,added,skipped,"
            "clusters,errors,ms) VALUES(?,?,?,?,?,?,?,?,?)",
            (started, started, trigger, ",".join(sources or []), added, skipped,
             clusters, _json(errors or []), ms))
        return cur.lastrowid


def recent_runs(limit=10):
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()]
    for r in rows:
        r["errors"] = _loads(r.get("errors"), [])
    return rows


def purge_older_than(days=180):
    """正文保留期：超过 days 的条目只删 content，保留标题/摘要/链接。"""
    cutoff = (datetime.now(TZ) - timedelta(days=int(days))).isoformat(timespec="seconds")
    with connect() as conn:
        cur = conn.execute(
            "UPDATE items SET content='' WHERE created_at < ? AND content<>''",
            (cutoff,))
        return cur.rowcount
