# -*- coding: utf-8 -*-
"""events · SQLite 存储层。

建表 / upsert / 查询全部在这，server.py 只管路由。
去重口径（写死）：
  联播  (日期, 原链)
  指标  (code, period)
  日历  fe_code
"""
from __future__ import annotations

import os
import sqlite3
import time
from typing import Any, Iterable

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))          # gongzuotai
# 数据目录可用环境变量改（EVENTS_DATA_DIR）——验收脚本要起一个空库实例，
# 验证「没数据时显示暂无数据」而不是显示 0。
DATA_DIR = os.environ.get("EVENTS_DATA_DIR") or os.path.join(ROOT, "data", "events")
DB_PATH = os.path.join(DATA_DIR, "events.db")

SCHEMA = """
PRAGMA journal_mode=WAL;

-- 联播：一期一行
CREATE TABLE IF NOT EXISTS xwlb_episode (
  d            TEXT PRIMARY KEY,        -- '2026-10-23'
  title        TEXT NOT NULL,           -- '新闻联播 2026/10/23'
  page_url     TEXT NOT NULL,           -- 央视网日归档页（只做人工审查外链）
  item_count   INTEGER NOT NULL,        -- 正片条目数（不含「完整版」汇总行）
  total_dur    TEXT,                    -- '00:30:01'，取不到为 NULL
  fetched_at   TEXT NOT NULL
);

-- 联播条目
CREATE TABLE IF NOT EXISTS xwlb_item (
  id           INTEGER PRIMARY KEY,
  d            TEXT NOT NULL REFERENCES xwlb_episode(d),
  seq          INTEGER NOT NULL,
  title        TEXT NOT NULL,
  url          TEXT NOT NULL,           -- 央视网每条原链（只做人工审查外链）
  duration     TEXT,                    -- '00:01:47'，解析不出为 NULL
  is_full      INTEGER NOT NULL DEFAULT 0,
  UNIQUE(d, url)
);

-- 指标定义（含准入状态，这是质保字段）
CREATE TABLE IF NOT EXISTS metric_def (
  code           TEXT PRIMARY KEY,      -- 'gdp' | 'cpi' | ...
  name           TEXT NOT NULL,
  unit           TEXT,
  freq           TEXT NOT NULL,         -- 'month' | 'quarter' | 'year'
  report_name    TEXT NOT NULL,         -- 'RPT_ECONOMY_CPI' 或世行指标码 'SP.POP.TOTL'
  value_field    TEXT NOT NULL,         -- 'NATIONAL_SAME'；世行固定 'value'
  value_label    TEXT,
  value_kind     TEXT NOT NULL,         -- 'level' | 'rate' | 'index'
  yoy_field      TEXT,
  yoy_label      TEXT,
  yoy_kind       TEXT DEFAULT 'rate',   -- 'rate' 同比是百分比 | 'delta' 同比是绝对增减
  value2_field   TEXT,
  value2_label   TEXT,
  value_scale    REAL DEFAULT 1,        -- 只影响展示（库里存原始值）
  source         TEXT DEFAULT 'eastmoney',  -- 'eastmoney' | 'worldbank'
  verify         TEXT NOT NULL,         -- 'ok' | 'unverified' | 'rejected'
  verify_note    TEXT,
  org_note       TEXT,
  official_url   TEXT,
  sort           INTEGER DEFAULT 0
);

-- 指标数据点
CREATE TABLE IF NOT EXISTS metric_point (
  code        TEXT NOT NULL REFERENCES metric_def(code),
  period      TEXT NOT NULL,            -- '2026-09' | '2026Q3'
  period_text TEXT NOT NULL,            -- 第三方原文 '2026年09月份'
  value       REAL NOT NULL,
  value2      REAL,
  yoy         REAL,
  report_date TEXT NOT NULL,            -- 第三方给的 REPORT_DATE
  PRIMARY KEY(code, period)
);

-- 发布日历
CREATE TABLE IF NOT EXISTS calendar_event (
  fe_code    TEXT PRIMARY KEY,
  start_at   TEXT NOT NULL,             -- '2026-10-27 09:30'
  name       TEXT NOT NULL,
  city       TEXT,                      -- '中国'
  fe_type    TEXT,
  fetched_at TEXT NOT NULL
);

-- 源状态
CREATE TABLE IF NOT EXISTS source_state (
  source           TEXT PRIMARY KEY,
  last_ok_at       TEXT,
  last_fail_at     TEXT,
  last_error       TEXT,
  consecutive_fails INTEGER DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_item_d     ON xwlb_item(d, seq);
CREATE INDEX IF NOT EXISTS idx_point_code ON metric_point(code, period);
CREATE INDEX IF NOT EXISTS idx_cal_start  ON calendar_event(start_at);
"""


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def connect() -> sqlite3.Connection:
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()


# 老库补列：CREATE TABLE IF NOT EXISTS 不会给已存在的表加字段，
# 所以这里查一遍 PRAGMA table_info，缺哪列补哪列。
MIGRATIONS = {
    "metric_def": {
        "value_scale": "REAL DEFAULT 1",
        "source": "TEXT DEFAULT 'eastmoney'",
        "yoy_kind": "TEXT DEFAULT 'rate'",
    },
}


def _migrate(conn: sqlite3.Connection) -> None:
    for table, cols in MIGRATIONS.items():
        try:
            have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        except sqlite3.Error:
            continue
        if not have:
            continue
        for col, ddl in cols.items():
            if col not in have:
                try:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
                except sqlite3.Error:
                    pass


# ══════════════════════════════════════════════════════════════════════════════
# 写
# ══════════════════════════════════════════════════════════════════════════════
def upsert_episode(conn: sqlite3.Connection, ep: dict[str, Any]) -> None:
    conn.execute(
        """INSERT INTO xwlb_episode (d, title, page_url, item_count, total_dur, fetched_at)
           VALUES (?,?,?,?,?,?)
           ON CONFLICT(d) DO UPDATE SET
             title=excluded.title, page_url=excluded.page_url,
             item_count=excluded.item_count, total_dur=excluded.total_dur,
             fetched_at=excluded.fetched_at""",
        (ep["d"], ep["title"], ep["page_url"], ep["item_count"], ep["total_dur"], ep["fetched_at"]),
    )


def upsert_items(conn: sqlite3.Connection, d: str, items: Iterable[dict[str, Any]]) -> int:
    n = 0
    for it in items:
        cur = conn.execute(
            """INSERT INTO xwlb_item (d, seq, title, url, duration, is_full)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(d, url) DO UPDATE SET
                 seq=excluded.seq, title=excluded.title,
                 duration=excluded.duration, is_full=excluded.is_full""",
            (d, it["seq"], it["title"], it["url"], it["duration"], it["is_full"]),
        )
        if cur.rowcount:
            n += 1
    return n


def upsert_metric_points(conn: sqlite3.Connection, code: str,
                         points: Iterable[dict[str, Any]]) -> int:
    n = 0
    for p in points:
        conn.execute(
            """INSERT INTO metric_point (code, period, period_text, value, value2, yoy, report_date)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(code, period) DO UPDATE SET
                 period_text=excluded.period_text, value=excluded.value,
                 value2=excluded.value2, yoy=excluded.yoy,
                 report_date=excluded.report_date""",
            (code, p["period"], p["period_text"], p["value"], p["value2"], p["yoy"], p["report_date"]),
        )
        n += 1
    return n


def upsert_calendar(conn: sqlite3.Connection, events: Iterable[dict[str, Any]]) -> int:
    n = 0
    ts = now()
    for ev in events:
        conn.execute(
            """INSERT INTO calendar_event (fe_code, start_at, name, city, fe_type, fetched_at)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(fe_code) DO UPDATE SET
                 start_at=excluded.start_at, name=excluded.name,
                 city=excluded.city, fe_type=excluded.fe_type,
                 fetched_at=excluded.fetched_at""",
            (ev["fe_code"], ev["start_at"], ev["name"], ev.get("city"), ev.get("fe_type"), ts),
        )
        n += 1
    return n


def set_source_state(conn: sqlite3.Connection, source: str, ok: bool,
                     error: str | None = None, count_fail: bool = True) -> None:
    """记一次源的成功/失败。连续失败计数在这里维护（熔断用）。

    count_fail=False 用于「可选依赖没装」这类不是上游故障的情况：
    记下原因，但不打满熔断计数。
    """
    row = conn.execute(
        "SELECT consecutive_fails FROM source_state WHERE source=?", (source,)).fetchone()
    fails = (row["consecutive_fails"] if row else 0)
    if ok:
        conn.execute(
            """INSERT INTO source_state (source, last_ok_at, last_fail_at, last_error, consecutive_fails)
               VALUES (?,?,NULL,NULL,0)
               ON CONFLICT(source) DO UPDATE SET
                 last_ok_at=excluded.last_ok_at, last_error=NULL, consecutive_fails=0""",
            (source, now()),
        )
    else:
        if count_fail:
            fails += 1
        conn.execute(
            """INSERT INTO source_state (source, last_ok_at, last_fail_at, last_error, consecutive_fails)
               VALUES (?,NULL,?,?,?)
               ON CONFLICT(source) DO UPDATE SET
                 last_fail_at=excluded.last_fail_at, last_error=excluded.last_error,
                 consecutive_fails=excluded.consecutive_fails""",
            (source, now(), error, fails),
        )


# ══════════════════════════════════════════════════════════════════════════════
# 读
# ══════════════════════════════════════════════════════════════════════════════
def get_source_states(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for r in conn.execute("SELECT * FROM source_state"):
        out[r["source"]] = dict(r)
    return out


def list_episodes(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT d, title, page_url, item_count, total_dur, fetched_at "
        "FROM xwlb_episode ORDER BY d DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_episode(conn: sqlite3.Connection, d: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT d, title, page_url, item_count, total_dur, fetched_at "
        "FROM xwlb_episode WHERE d=?", (d,)).fetchone()
    if not row:
        return None
    ep = dict(row)
    items = conn.execute(
        "SELECT seq, title, url, duration, is_full FROM xwlb_item "
        "WHERE d=? ORDER BY is_full DESC, seq ASC", (d,)).fetchall()
    ep["items"] = [dict(i) for i in items]
    return ep


def list_metrics(conn: sqlite3.Connection, include_rejected: bool = False) -> list[dict[str, Any]]:
    sql = "SELECT * FROM metric_def"
    if not include_rejected:
        sql += " WHERE verify IN ('ok','unverified')"
    sql += " ORDER BY sort ASC, code ASC"
    return [dict(r) for r in conn.execute(sql)]


def get_metric(conn: sqlite3.Connection, code: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM metric_def WHERE code=?", (code,)).fetchone()
    return dict(row) if row else None


def metric_series(conn: sqlite3.Connection, code: str, limit: int = 36) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT period, period_text, value, value2, yoy, report_date
           FROM metric_point WHERE code=? ORDER BY period DESC LIMIT ?""",
        (code, limit)).fetchall()
    return [dict(r) for r in reversed(rows)]


def latest_points(conn: sqlite3.Connection, codes: Iterable[str]) -> dict[str, dict[str, Any]]:
    """取每个指标最新一期数据点（按 period 排序取最大）。"""
    out: dict[str, dict[str, Any]] = {}
    for code in codes:
        row = conn.execute(
            """SELECT period, period_text, value, value2, yoy, report_date
               FROM metric_point WHERE code=? ORDER BY period DESC LIMIT 1""",
            (code,)).fetchone()
        if row:
            out[code] = dict(row)
    return out


def list_calendar(conn: sqlite3.Connection, since: str | None = None,
                  until: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT fe_code, start_at, name, city, fe_type, fetched_at FROM calendar_event"
    params: list[Any] = []
    where = []
    if since:
        where.append("start_at >= ?")
        params.append(since)
    if until:
        where.append("start_at <= ?")
        params.append(until)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY start_at ASC"
    return [dict(r) for r in conn.execute(sql, params)]


def data_freshness(conn: sqlite3.Connection) -> str | None:
    """库内最近一次抓取时间（各源取最新）。"""
    stamps = []
    for sql in ("SELECT MAX(fetched_at) FROM xwlb_episode",
                "SELECT MAX(fetched_at) FROM calendar_event",
                "SELECT MAX(last_ok_at) FROM source_state"):
        r = conn.execute(sql).fetchone()
        if r and r[0]:
            stamps.append(str(r[0]))
    return max(stamps) if stamps else None
