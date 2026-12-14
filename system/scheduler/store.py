# -*- coding: utf-8 -*-
"""调度中心 / 审批 / 审计的 SQLite 存储层。"""
import hashlib
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
DB_DIR = os.path.join(BASE, "data")
DB_PATH = os.path.join(DB_DIR, "scheduler.db")
TZ = timezone(timedelta(hours=8))


def now():
    return datetime.now(TZ)


def iso(dt=None):
    return (dt or now()).isoformat(timespec="seconds")


def connect():
    os.makedirs(DB_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  type TEXT NOT NULL DEFAULT 'cron',          -- cron / interval / event / manual
  schedule TEXT NOT NULL DEFAULT '',
  target_url TEXT NOT NULL DEFAULT '',
  method TEXT NOT NULL DEFAULT 'POST',
  payload TEXT NOT NULL DEFAULT '{}',
  enabled INTEGER NOT NULL DEFAULT 1,
  risk TEXT NOT NULL DEFAULT 'L2',
  note TEXT NOT NULL DEFAULT '',
  next_run_at TEXT,
  last_run_at TEXT,
  last_status TEXT DEFAULT '',
  last_error TEXT DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id INTEGER,
  trigger TEXT NOT NULL,                      -- cron/manual/event/catchup/missed
  status TEXT NOT NULL,                       -- running/ok/fail/dead/skipped/missed
  slot TEXT DEFAULT '',
  attempt INTEGER DEFAULT 1,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  http_status INTEGER,
  response TEXT DEFAULT '',
  error TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_runs_job ON runs(job_id, id DESC);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  type TEXT NOT NULL,
  key TEXT DEFAULT '',
  source TEXT DEFAULT '',
  payload TEXT DEFAULT '{}',
  occurred_at TEXT NOT NULL,
  received_at TEXT NOT NULL,
  dedup_ttl INTEGER DEFAULT 600,
  dispatched INTEGER DEFAULT 0,
  note TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_events_type ON events(type, id DESC);
CREATE TABLE IF NOT EXISTS subscriptions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  event_type TEXT NOT NULL,                   -- 前缀匹配，如 health. 或 *
  url TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dead_letter (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id INTEGER,
  run_id INTEGER,
  reason TEXT DEFAULT '',
  payload TEXT DEFAULT '{}',
  created_at TEXT NOT NULL,
  replayed INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY,
  app TEXT NOT NULL DEFAULT 'agent',
  action TEXT NOT NULL,
  risk TEXT NOT NULL DEFAULT 'L2',
  title TEXT NOT NULL,
  payload TEXT NOT NULL DEFAULT '{}',
  dry_run TEXT NOT NULL DEFAULT '{}',
  impact TEXT DEFAULT '',
  undo TEXT NOT NULL DEFAULT '{}',
  target_url TEXT DEFAULT '',
  method TEXT DEFAULT 'POST',
  status TEXT NOT NULL DEFAULT 'pending',     -- pending/approved/rejected/executed/failed/expired/revoked/blocked
  note TEXT DEFAULT '',
  expires_at TEXT NOT NULL,
  created_at TEXT NOT NULL,
  decided_at TEXT,
  executed_at TEXT,
  undo_expires_at TEXT,
  result TEXT DEFAULT '',
  error TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_approvals_status ON approvals(status, id);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT DEFAULT '',
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  target TEXT DEFAULT '',
  before_json TEXT DEFAULT '',
  after_json TEXT DEFAULT '',
  approval_id TEXT DEFAULT '',
  at TEXT NOT NULL,
  hash_prev TEXT DEFAULT '',
  hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_audit_id ON audit(id DESC);
"""

SEED_JOBS = [
    {"name": "心跳检查", "type": "interval", "schedule": "900",
     "target_url": "http://127.0.0.1:58023/api/data/health", "method": "GET",
     "risk": "L0", "note": "每 15 分钟确认数据网关与适配器状态（轻接口）"},
    {"name": "晨报", "type": "cron", "schedule": "30 7 * * *",
     "target_url": "http://127.0.0.1:58022/api/briefing", "risk": "L1",
     "note": "每日 07:30 汇总待办/健康/资产/信息；Agent 未启动时记失败"},
    {"name": "周复盘", "type": "cron", "schedule": "0 20 * * 0",
     "target_url": "http://127.0.0.1:58022/api/review", "risk": "L1",
     "note": "每周日 20:00 生成周复盘摘要"},
    {"name": "情报采集", "type": "cron", "schedule": "5 */2 * * *",
     "target_url": "http://127.0.0.1:58025/api/ingest/run", "risk": "L1",
     "note": "每 2 小时采集一次并去重聚类；单源失败隔离，不影响其他任务"},
]


def init_db():
    with connect() as conn:
        conn.executescript(SCHEMA)
        n = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        if n == 0:
            t = iso()
            for j in SEED_JOBS:
                conn.execute(
                    """INSERT INTO jobs(name,type,schedule,target_url,method,payload,
                                        enabled,risk,note,created_at,updated_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (j["name"], j["type"], j["schedule"], j["target_url"],
                     j.get("method", "POST"), "{}", 1, j.get("risk", "L2"),
                     j.get("note", ""), t, t))
    return DB_PATH


# ---------------------------------------------------------------- 通用查询
def rows(sql, args=()):
    with connect() as conn:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


def one(sql, args=()):
    res = rows(sql, args)
    return res[0] if res else None


def scalar(sql, args=()):
    with connect() as conn:
        r = conn.execute(sql, args).fetchone()
        return r[0] if r else None


def execute(sql, args=()):
    with connect() as conn:
        cur = conn.execute(sql, args)
        return cur.lastrowid


def _digest(payload):
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def audit(actor, action, target="", before=None, after=None,
          approval_id="", run_id="", note=""):
    """追加一条审计记录，并把上一条的 hash 串起来（防篡改链）。"""
    prev = scalar("SELECT hash FROM audit ORDER BY id DESC LIMIT 1") or ""
    at = iso()
    head = {"run_id": str(run_id), "actor": actor, "action": action, "target": target,
            "before": before, "after": after, "approval_id": approval_id,
            "at": at, "note": note}
    h = hashlib.sha256((prev + _digest(head)).encode("utf-8")).hexdigest()
    execute("""INSERT INTO audit(run_id,actor,action,target,before_json,after_json,
                                approval_id,at,hash_prev,hash)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (str(run_id), actor, action, target,
             json.dumps(before, ensure_ascii=False) if before is not None else "",
             json.dumps(after, ensure_ascii=False) if after is not None else "",
             approval_id, at, prev, h))
    return h


def next_approval_id():
    prefix = "ap_%s_" % now().strftime("%Y%m%d")
    n = scalar("SELECT COUNT(*) FROM approvals WHERE id LIKE ?", (prefix + "%",)) or 0
    return "%s%03d" % (prefix, n + 1)
