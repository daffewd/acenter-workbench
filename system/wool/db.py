# -*- coding: utf-8 -*-
"""羊毛看板 · 数据库层（SQLite + WAL）

数据落 data/wool/wool.db。结构见 docs/wool_羊毛看板设计开发文档.md §6。
铁律：只存业务数据，不存任何密码/凭据（邮箱凭据只在运行时从账号应用内存取）。
"""
import os
import sqlite3
import threading

BASE = os.path.dirname(os.path.abspath(__file__))                 # system/wool
ROOT = os.path.dirname(os.path.dirname(BASE))                     # gongzuotai
DATA_DIR = os.path.join(ROOT, "data", "wool")
DB_PATH = os.path.join(DATA_DIR, "wool.db")
SHOTS_DIR = os.path.join(DATA_DIR, "shots")

SCHEMA_VERSION = "1"

_local = threading.local()


def ensure_dirs():
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(SHOTS_DIR, exist_ok=True)
    return DATA_DIR


def connect():
    """每个线程一个连接（WAL 下多线程读、写串行化由 SQLite 自己保证）。"""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        return conn
    ensure_dirs()
    conn = sqlite3.connect(DB_PATH, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=8000")
    conn.execute("PRAGMA synchronous=NORMAL")
    _local.conn = conn
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS channel (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  name       TEXT NOT NULL UNIQUE,
  kind       TEXT NOT NULL,
  alias      TEXT DEFAULT '',
  note       TEXT DEFAULT '',
  builtin    INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  name          TEXT NOT NULL,
  url           TEXT DEFAULT '',
  trust         TEXT NOT NULL DEFAULT 'T3',
  note          TEXT DEFAULT '',
  last_check_at TEXT DEFAULT '',
  last_status   TEXT DEFAULT '',
  created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deal (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  title            TEXT NOT NULL,
  channel_id       INTEGER REFERENCES channel(id),
  category         TEXT DEFAULT '',
  reward_type      TEXT NOT NULL DEFAULT 'cash',
  reward_amount    REAL NOT NULL DEFAULT 0,
  reward_unit      TEXT DEFAULT '元',
  reward_desc      TEXT DEFAULT '',
  threshold_amount REAL NOT NULL DEFAULT 0,
  eligibility      TEXT DEFAULT '',
  start_at         TEXT DEFAULT '',
  end_at           TEXT DEFAULT '',
  code             TEXT DEFAULT '',
  code_deadline_at TEXT DEFAULT '',
  claim_url        TEXT DEFAULT '',
  evidence_url     TEXT DEFAULT '',
  source_id        INTEGER REFERENCES source(id),
  verify_state     TEXT NOT NULL DEFAULT 'unverified',
  verify_note      TEXT DEFAULT '',
  status           TEXT NOT NULL DEFAULT 'draft',
  priority         REAL NOT NULL DEFAULT 0,
  tags             TEXT DEFAULT '',
  note             TEXT DEFAULT '',
  sensitive        INTEGER NOT NULL DEFAULT 0,
  claimed_at       TEXT DEFAULT '',
  done_at          TEXT DEFAULT '',
  deleted_at       TEXT DEFAULT '',
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS action (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  deal_id     INTEGER NOT NULL REFERENCES deal(id),
  kind        TEXT NOT NULL,
  amount      REAL NOT NULL DEFAULT 0,
  happened_at TEXT NOT NULL,
  note        TEXT DEFAULT '',
  created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reminder (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  deal_id    INTEGER NOT NULL REFERENCES deal(id),
  kind       TEXT NOT NULL,
  remind_at  TEXT NOT NULL,
  days_left  INTEGER NOT NULL DEFAULT 0,
  done       INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
  id     INTEGER PRIMARY KEY AUTOINCREMENT,
  ts     TEXT NOT NULL,
  actor  TEXT NOT NULL DEFAULT 'user',
  action TEXT NOT NULL,
  target TEXT DEFAULT '',
  detail TEXT DEFAULT ''
);

-- 邮件采集的原始命中记录（保留证据，不重复抓取）
CREATE TABLE IF NOT EXISTS mail_hit (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  source     TEXT NOT NULL,
  source_id  TEXT NOT NULL,
  from_addr  TEXT DEFAULT '',
  from_name  TEXT DEFAULT '',
  subject    TEXT DEFAULT '',
  sent_at    TEXT DEFAULT '',
  link       TEXT DEFAULT '',
  snippet    TEXT DEFAULT '',
  body       TEXT DEFAULT '',
  fetched_at TEXT NOT NULL,
  deal_id    INTEGER REFERENCES deal(id),
  UNIQUE(source, source_id)
);

-- LLM 抽取出来的草稿（人工确认前不入 deal 表）
CREATE TABLE IF NOT EXISTS draft (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  mail_hit_id INTEGER REFERENCES mail_hit(id),
  origin      TEXT DEFAULT 'mail',
  raw         TEXT DEFAULT '',
  payload     TEXT DEFAULT '',
  confidence  REAL NOT NULL DEFAULT 0,
  promoted    INTEGER NOT NULL DEFAULT 0,
  deal_id     INTEGER REFERENCES deal(id),
  created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_deal_status   ON deal(status, deleted_at);
CREATE INDEX IF NOT EXISTS idx_deal_end      ON deal(end_at);
CREATE INDEX IF NOT EXISTS idx_deal_channel  ON deal(channel_id);
CREATE INDEX IF NOT EXISTS idx_deal_priority ON deal(priority DESC);
CREATE INDEX IF NOT EXISTS idx_action_deal   ON action(deal_id);
CREATE INDEX IF NOT EXISTS idx_action_time   ON action(happened_at);
CREATE INDEX IF NOT EXISTS idx_reminder_time ON reminder(remind_at, done);
CREATE INDEX IF NOT EXISTS idx_mailhit       ON mail_hit(source, fetched_at);
CREATE INDEX IF NOT EXISTS idx_draft         ON draft(promoted, created_at);
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS deal_fts USING fts5(
  title, reward_desc, tags, note,
  content='', tokenize='unicode61'
);
"""

# 内置渠道种子（只读可改）
SEED_CHANNELS = [
    ("招商银行", "bank"), ("工商银行", "bank"), ("建设银行", "bank"),
    ("中国银行", "bank"), ("农业银行", "bank"), ("交通银行", "bank"),
    ("兴业银行", "bank"), ("民生银行", "bank"), ("光大银行", "bank"),
    ("中信银行", "bank"), ("平安银行", "bank"), ("邮储银行", "bank"),
    ("支付宝", "ecom"), ("微信支付", "ecom"), ("云闪付", "ecom"),
    ("京东", "ecom"), ("天猫", "ecom"), ("拼多多", "ecom"),
    ("美团", "ecom"), ("饿了么", "ecom"), ("抖音电商", "ecom"),
    ("中国移动", "telecom"), ("中国联通", "telecom"), ("中国电信", "telecom"),
    ("Muse", "ai"), ("ChatGPT", "ai"), ("Claude", "ai"),
    ("国家电网", "local"), ("公交地铁", "local"), ("商超", "local"),
]


def init_db():
    conn = connect()
    conn.executescript(SCHEMA)
    try:
        conn.executescript(FTS_SCHEMA)
    except sqlite3.OperationalError:
        pass  # 没编译 FTS5 的 Python 就跳过，全文检索降级为 LIKE
    now = now_iso()
    for name, kind in SEED_CHANNELS:
        conn.execute(
            "INSERT OR IGNORE INTO channel(name, kind, builtin, created_at, updated_at)"
            " VALUES(?,?,1,?,?)", (name, kind, now, now))
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
                 (SCHEMA_VERSION,))
    return conn


def now_iso():
    import datetime
    return datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()


def fts_enabled():
    conn = connect()
    try:
        conn.execute("SELECT 1 FROM deal_fts LIMIT 1")
        return True
    except sqlite3.OperationalError:
        return False


def audit(conn, action, target="", detail="", actor="user"):
    conn.execute(
        "INSERT INTO audit_log(ts, actor, action, target, detail) VALUES(?,?,?,?,?)",
        (now_iso(), actor, action, str(target), str(detail)))
