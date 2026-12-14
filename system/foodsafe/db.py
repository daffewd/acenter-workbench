# -*- coding: utf-8 -*-
"""SQLite 存储（SQLite WAL）——扫描记录、关注词、新闻快照。

- 数据库：data/foodsafe/foodsafe.db
- WAL 模式：读写并发安全（工作台的桌面卡片也会读）
- 所有写操作走一个连接一把锁；读操作各自开连接（WAL 下并发读安全）
"""
import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
DATA_DIR = os.path.join(ROOT, "data", "foodsafe")
DB_PATH = os.path.join(DATA_DIR, "foodsafe.db")
IMAGE_DIR = os.path.join(DATA_DIR, "images")

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS scan (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at   TEXT NOT NULL,
    day          TEXT NOT NULL,
    dish_name    TEXT DEFAULT '',
    cuisine      TEXT DEFAULT '',
    confidence   REAL,
    image_file   TEXT DEFAULT '',
    totals       TEXT DEFAULT '{}',
    items        TEXT DEFAULT '[]',
    risks        TEXT DEFAULT '[]',
    advice       TEXT DEFAULT '[]',
    allergens    TEXT DEFAULT '[]',
    dri          TEXT DEFAULT '{}',
    completeness REAL DEFAULT 0,
    provider     TEXT DEFAULT '',
    model        TEXT DEFAULT '',
    elapsed_ms   INTEGER DEFAULT 0,
    note         TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_scan_day ON scan(day);

CREATE TABLE IF NOT EXISTS watch (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    keyword    TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


def now_iso():
    return datetime.now(TZ).isoformat(timespec="seconds")


def today():
    return datetime.now(TZ).strftime("%Y-%m-%d")


def ensure_dirs():
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(IMAGE_DIR, exist_ok=True)


def connect():
    ensure_dirs()
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=8000")
    return conn


def init():
    with _lock:
        conn = connect()
        try:
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()


# ══════════════════════════════════════════════════════════════════════════════
# 扫描记录
# ══════════════════════════════════════════════════════════════════════════════
def save_scan(record):
    """写入一条识别记录，返回新 id。"""
    ensure_dirs()
    cols = ("created_at", "day", "dish_name", "cuisine", "confidence",
            "image_file", "totals", "items", "risks", "advice", "allergens",
            "dri", "completeness", "provider", "model", "elapsed_ms", "note")
    vals = (
        record.get("created_at") or now_iso(),
        record.get("day") or today(),
        record.get("dish_name") or "",
        record.get("cuisine") or "",
        record.get("confidence"),
        record.get("image_file") or "",
        json.dumps(record.get("totals") or {}, ensure_ascii=False),
        json.dumps(record.get("items") or [], ensure_ascii=False),
        json.dumps(record.get("risks") or [], ensure_ascii=False),
        json.dumps(record.get("advice") or [], ensure_ascii=False),
        json.dumps(record.get("allergens") or [], ensure_ascii=False),
        json.dumps(record.get("dri") or {}, ensure_ascii=False),
        record.get("completeness") or 0,
        record.get("provider") or "",
        record.get("model") or "",
        int(record.get("elapsed_ms") or 0),
        record.get("note") or "",
    )
    if len(cols) != len(vals):        # 防止列与值个数错位（占位符个数由长度生成）
        raise ValueError("save_scan: 列数 %d 与值数 %d 不一致" % (len(cols), len(vals)))
    sql = ("INSERT INTO scan (%s) VALUES (%s)"
           % (", ".join(cols), ", ".join("?" * len(vals))))
    with _lock:
        conn = connect()
        try:
            cur = conn.execute(sql, vals)
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()


def list_scans(limit=50, offset=0, day=None):
    conn = connect()
    try:
        if day:
            cur = conn.execute(
                "SELECT * FROM scan WHERE day=? ORDER BY id DESC LIMIT ? OFFSET ?",
                (day, int(limit), int(offset)))
        else:
            cur = conn.execute(
                "SELECT * FROM scan ORDER BY id DESC LIMIT ? OFFSET ?",
                (int(limit), int(offset)))
        rows = cur.fetchall()
    finally:
        conn.close()
    return [_row_to_scan(r) for r in rows]


def get_scan(scan_id):
    conn = connect()
    try:
        cur = conn.execute("SELECT * FROM scan WHERE id=?", (int(scan_id),))
        row = cur.fetchone()
    finally:
        conn.close()
    return _row_to_scan(row) if row else None


def delete_scan(scan_id):
    with _lock:
        conn = connect()
        try:
            cur = conn.execute("DELETE FROM scan WHERE id=?", (int(scan_id),))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def _row_to_scan(row):
    if row is None:
        return None
    d = dict(row)
    for key in ("totals", "items", "risks", "advice", "allergens", "dri"):
        try:
            d[key] = json.loads(d.get(key) or ("[]" if key in ("items", "risks", "advice", "allergens") else "{}"))
        except (TypeError, ValueError):
            d[key] = [] if key in ("items", "risks", "advice", "allergens") else {}
    d["image_url"] = ("/api/image/%s" % d["image_file"]) if d.get("image_file") else ""
    return d


def scan_totals(limit=500, days=None):
    """取最近若干条记录的 totals，用于每日摄入统计。"""
    conn = connect()
    try:
        if days:
            cur = conn.execute(
                "SELECT day, totals FROM scan WHERE day >= ? ORDER BY id DESC LIMIT ?",
                (days, int(limit)))
        else:
            cur = conn.execute(
                "SELECT day, totals FROM scan ORDER BY id DESC LIMIT ?", (int(limit),))
        rows = cur.fetchall()
    finally:
        conn.close()
    out = []
    for row in rows:
        try:
            totals = json.loads(row["totals"] or "{}")
        except (TypeError, ValueError):
            totals = {}
        out.append({"day": row["day"], "totals": totals})
    return out


# ══════════════════════════════════════════════════════════════════════════════
# 关注词
# ══════════════════════════════════════════════════════════════════════════════
def list_watch():
    conn = connect()
    try:
        cur = conn.execute("SELECT * FROM watch ORDER BY id DESC")
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def add_watch(keyword):
    keyword = (keyword or "").strip()
    if not keyword:
        return None
    with _lock:
        conn = connect()
        try:
            cur = conn.execute(
                "INSERT OR IGNORE INTO watch (keyword, created_at) VALUES (?,?)",
                (keyword, now_iso()))
            conn.commit()
            if cur.rowcount:
                return cur.lastrowid
        finally:
            conn.close()
    return None


def delete_watch(watch_id):
    with _lock:
        conn = connect()
        try:
            cur = conn.execute("DELETE FROM watch WHERE id=?", (int(watch_id),))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def watch_keywords():
    return [w["keyword"] for w in list_watch() if w.get("keyword")]


# ══════════════════════════════════════════════════════════════════════════════
# KV
# ══════════════════════════════════════════════════════════════════════════════
def kv_get(key, default=None):
    conn = connect()
    try:
        cur = conn.execute("SELECT value FROM kv WHERE key=?", (key,))
        row = cur.fetchone()
        return row["value"] if row else default
    finally:
        conn.close()


def kv_set(key, value):
    with _lock:
        conn = connect()
        try:
            conn.execute("INSERT INTO kv (key, value) VALUES (?,?)"
                         " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (key, str(value)))
            conn.commit()
        finally:
            conn.close()


# ══════════════════════════════════════════════════════════════════════════════
# 图片
# ══════════════════════════════════════════════════════════════════════════════
def save_image(data_url, scan_id=None):
    """把识别用的图片存盘，返回文件名。"""
    import base64
    ensure_dirs()
    if not isinstance(data_url, str) or "," not in data_url:
        return ""
    head, _, b64 = data_url.partition(",")
    try:
        raw = base64.b64decode(b64, validate=False)
    except Exception:
        return ""
    if not raw:
        return ""
    stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S")
    name = "%s-%s.jpg" % (stamp, scan_id or "raw")
    with _lock:
        with open(os.path.join(IMAGE_DIR, name), "wb") as fh:
            fh.write(raw)
    return name


def image_path(name):
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return ""
    path = os.path.join(IMAGE_DIR, name)
    return path if os.path.isfile(path) else ""


def counts():
    conn = connect()
    try:
        cur = conn.execute(
            "SELECT (SELECT COUNT(*) FROM scan), (SELECT COUNT(*) FROM watch)")
        row = cur.fetchone()
        return {"scans": row[0], "watch": row[1]}
    finally:
        conn.close()
