# -*- coding: utf-8 -*-
"""Agent 最小存储：会话 / 消息 / 记忆。"""
import json
import os
import re
import sqlite3
import time
import uuid
from datetime import datetime, timedelta, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
DB_DIR = os.path.join(BASE, "data")
DB_PATH = os.path.join(DB_DIR, "agent.db")
TZ = timezone(timedelta(hours=8))


def now_iso():
    return datetime.now(TZ).isoformat(timespec="seconds")


def connect():
    os.makedirs(DB_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  title TEXT DEFAULT '',
  route TEXT DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  route TEXT DEFAULT '',
  tools TEXT DEFAULT '[]',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_msg_session ON messages(session_id, id);
CREATE TABLE IF NOT EXISTS memories (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT NOT NULL,
  value TEXT NOT NULL,
  source TEXT DEFAULT 'agent',
  created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_memory_key ON memories(key);
-- 跨会话召回：FTS5 存 2-gram 文本，rowid 对齐 messages.id
CREATE VIRTUAL TABLE IF NOT EXISTS msg_fts USING fts5(bg);
"""

FTS_READY = [None]


def _grams(text):
    """中文切 2-gram、英文切词；SQLite FTS5 的 unicode61 不切中文，只能自己切好再索引。"""
    s = str(text or "").lower()
    toks = []
    for word in re.findall(r"[a-z0-9_]{2,}", s):
        toks.append(word)
    for seg in re.findall(r"[\u4e00-\u9fa5]+", s):
        if len(seg) == 1:
            toks.append(seg)
        else:
            toks.extend(seg[i:i + 2] for i in range(len(seg) - 1))
    return toks


def _fts_ok(conn):
    if FTS_READY[0] is None:
        try:
            conn.execute("SELECT count(*) FROM msg_fts").fetchone()
            FTS_READY[0] = True
        except sqlite3.Error:
            FTS_READY[0] = False
    return FTS_READY[0]


def _index_message(conn, mid, content):
    if not content or len(content) < 8:
        return
    try:
        conn.execute("INSERT OR REPLACE INTO msg_fts(rowid,bg) VALUES(?,?)",
                     (mid, " ".join(_grams(content))))
    except sqlite3.Error:
        pass


def _rebuild_index(conn):
    """老库升级后补索引；只在条数对不上时做一次全量重建。"""
    try:
        n_msg = conn.execute("SELECT count(*) FROM messages WHERE length(content)>=8"
                             ).fetchone()[0]
        n_fts = conn.execute("SELECT count(*) FROM msg_fts").fetchone()[0]
        if n_fts >= n_msg:
            return
        conn.execute("DELETE FROM msg_fts")
        for r in conn.execute("SELECT id,content FROM messages WHERE length(content)>=8 "
                              "ORDER BY id DESC LIMIT 5000"):
            _index_message(conn, r["id"], r["content"])
    except sqlite3.Error:
        pass


def init_db():
    with connect() as conn:
        conn.executescript(SCHEMA)
        if _fts_ok(conn):
            _rebuild_index(conn)


def recall(query, limit=3, exclude_session=""):
    """跨会话召回相关历史（返回旧对话片段，供模型参考「以前说过什么」）。"""
    toks = _grams(query)[:24]
    if not toks:
        return []
    expr = " OR ".join('"%s"' % t.replace('"', "") for t in toks)
    sql = ("SELECT m.id, m.session_id, m.role, m.content, m.created_at, bm25(msg_fts) AS score "
           "FROM msg_fts JOIN messages m ON m.id = msg_fts.rowid "
           "WHERE msg_fts MATCH ?")
    args = [expr]
    if exclude_session:
        sql += " AND m.session_id != ?"
        args.append(exclude_session)
    sql += " ORDER BY score LIMIT ?"
    args.append(max(limit * 4, 8))          # 先多取一些，过滤后再截断
    try:
        with connect() as conn:
            if not _fts_ok(conn):
                return []
            rows = [dict(r) for r in conn.execute(sql, args)]
    except sqlite3.Error:
        return []
    # bm25 只保证「至少命中一个 2-gram」，短词会把无关消息也带上来；
    # 这里再按命中词数过滤一次，宁可少召回也不塞噪声给模型。
    need = 2 if len(toks) >= 4 else 1
    out = []
    for r in rows:
        content = r["content"] or ""
        if len(content) < 8:
            continue
        if len(set(_grams(content)) & set(toks)) < need:
            continue
        out.append({"text": content[:240], "role": r["role"],
                    "at": r["created_at"][:16], "session_id": r["session_id"]})
    return out[:limit]


def new_session(title=""):
    sid = "s_" + uuid.uuid4().hex[:10]
    t = now_iso()
    with connect() as conn:
        conn.execute("INSERT INTO sessions(id,title,created_at,updated_at) VALUES(?,?,?,?)",
                     (sid, title[:80], t, t))
    return sid


def touch_session(sid, route):
    with connect() as conn:
        conn.execute("UPDATE sessions SET route=?, updated_at=? WHERE id=?",
                     (route, now_iso(), sid))


def list_sessions(limit=30):
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM sessions ORDER BY updated_at DESC LIMIT ?", (limit,))]


def add_message(sid, role, content, route="", tools=None):
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO messages(session_id,role,content,route,tools,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (sid, role, content, route,
             json.dumps(tools or [], ensure_ascii=False), now_iso()))
        if _fts_ok(conn):
            _index_message(conn, cur.lastrowid, content)


def messages(sid, limit=100):
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM messages WHERE session_id=? ORDER BY id ASC LIMIT ?",
            (sid, limit))]
    for r in rows:
        try:
            r["tools"] = json.loads(r.get("tools") or "[]")
        except Exception:                                      # noqa: BLE001
            r["tools"] = []
    return rows


def memory_set(key, value, source="agent"):
    with connect() as conn:
        conn.execute("INSERT INTO memories(key,value,source,created_at) VALUES(?,?,?,?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                     "source=excluded.source, created_at=excluded.created_at",
                     (key, value, source, now_iso()))


def memory_get(key):
    with connect() as conn:
        r = conn.execute("SELECT value FROM memories WHERE key=?", (key,)).fetchone()
        return r["value"] if r else None


def memory_list(limit=50):
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM memories ORDER BY id DESC LIMIT ?", (limit,))]
