# -*- coding: utf-8 -*-
"""
db.py — SQLite 数据访问（标准库 sqlite3）

两个库：
- data/diskmaster/index.db   扫描索引（files + dirs 增量快照 + scan_runs）
- data/diskmaster/history.db 每日空间快照 + 清理历史

全部 WAL 模式，幂等写入；扫描进程异常退出后可安全重入。
"""
import os
import sqlite3
import time

INDEX_DB = "index.db"
HISTORY_DB = "history.db"

_SCHEMA_INDEX = """
CREATE TABLE IF NOT EXISTS files (
  path       TEXT PRIMARY KEY,
  size       INTEGER,
  mtime      REAL,
  atime      REAL,
  is_dir     INTEGER DEFAULT 0,
  category   TEXT DEFAULT 'other',
  flags      TEXT DEFAULT '',
  scanned_at REAL
);
CREATE INDEX IF NOT EXISTS idx_files_size ON files(size);
CREATE INDEX IF NOT EXISTS idx_files_cat  ON files(category);
CREATE TABLE IF NOT EXISTS dirs (
  path      TEXT PRIMARY KEY,
  mtime     REAL,
  child_n   INTEGER
);
CREATE TABLE IF NOT EXISTS scan_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  drive TEXT, mode TEXT,
  started_at REAL, finished_at REAL,
  files_scanned INTEGER, bytes_scanned INTEGER, skipped INTEGER
);
"""

_SCHEMA_HISTORY = """
CREATE TABLE IF NOT EXISTS daily_snapshot (
  date TEXT, drive TEXT,
  total INTEGER, used INTEGER, free INTEGER, cleanable_est INTEGER,
  PRIMARY KEY(date, drive)
);
CREATE TABLE IF NOT EXISTS clean_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT, category TEXT,
  count INTEGER, bytes INTEGER, mode TEXT, ok INTEGER, fail INTEGER
);
"""


class DB:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        os.makedirs(data_dir, exist_ok=True)
        self.index_path = os.path.join(data_dir, INDEX_DB)
        self.history_path = os.path.join(data_dir, HISTORY_DB)
        self._init(self.index_path, _SCHEMA_INDEX)
        self._init(self.history_path, _SCHEMA_HISTORY)

    @staticmethod
    def _init(path, schema):
        conn = sqlite3.connect(path, timeout=30)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(schema)
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------ index.db
    def conn_index(self):
        conn = sqlite3.connect(self.index_path, timeout=30)
        # 扫描时每个目录都会 commit，synchronous=FULL 等于每次都 fsync，
        # 十几万目录就是十几万次刷盘；索引库丢了重扫即可，用 NORMAL。
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def upsert_file(self, conn, row):
        conn.execute(
            """INSERT OR REPLACE INTO files
               (path, size, mtime, atime, is_dir, category, flags, scanned_at)
               VALUES (?,?,?,?,?,?,?,?)""", row)

    def upsert_files(self, conn, rows):
        """批量写入：逐条 execute 的 Python↔SQLite 往返是扫描的主要开销之一。"""
        if not rows:
            return
        conn.executemany(
            """INSERT OR REPLACE INTO files
               (path, size, mtime, atime, is_dir, category, flags, scanned_at)
               VALUES (?,?,?,?,?,?,?,?)""", rows)

    @staticmethod
    def _range(prefix):
        """把目录前缀转成主键可用的 [lo, hi) 区间。

        path 是 TEXT PRIMARY KEY，但 path LIKE 'C:\\xxx%' 走不了索引
        （LIKE 默认大小写不敏感），在 100 万行的库上是全表扫描，实测单次 157ms。
        改用区间比较就能命中 sqlite_autoindex_files_1，实测 0.1ms。
        """
        p = prefix if prefix.endswith("\\") else prefix + "\\"
        return p, p[:-1] + chr(ord(p[-1]) + 1)

    def delete_files_under(self, conn, prefix):
        """删除某目录前缀下已失效的索引（该目录本次全量重扫前先清空）。"""
        lo, hi = self._range(prefix)
        conn.execute("DELETE FROM files WHERE path >= ? AND path < ?", (lo, hi))

    def delete_stale_direct(self, conn, dirpath, run_start):
        """删除 dirpath 的【直接子文件】中本次扫描未更新（已消失）的项。

        仅处理一层（不含子目录），子目录索引由子目录自身的扫描负责，
        避免增量模式下父目录重扫误删未变化子目录的索引。
        """
        lo, hi = self._range(dirpath)
        # instr(去掉前缀后的剩余部分, '\\') = 0 → 只有一层，即直接子文件
        conn.execute(
            """DELETE FROM files
               WHERE is_dir=0 AND path >= ? AND path < ? AND scanned_at != ?
                 AND instr(substr(path, ?), '\\') = 0""",
            (lo, hi, run_start, len(lo) + 1))

    def upsert_dir(self, conn, path, mtime, child_n):
        conn.execute("INSERT OR REPLACE INTO dirs (path, mtime, child_n) VALUES (?,?,?)",
                     (path, mtime, child_n))

    def get_dir(self, conn, path):
        cur = conn.execute("SELECT mtime, child_n FROM dirs WHERE path=?", (path,))
        return cur.fetchone()

    def delete_dir_under(self, conn, prefix):
        """清除某前缀下的 dirs 快照（该目录结构变化时）。"""
        lo, hi = self._range(prefix)
        conn.execute("DELETE FROM dirs WHERE path >= ? AND path < ?", (lo, hi))

    def last_run(self, drive):
        conn = self.conn_index()
        try:
            cur = conn.execute(
                "SELECT drive, mode, started_at, finished_at, files_scanned, "
                "bytes_scanned, skipped FROM scan_runs WHERE drive=? "
                "ORDER BY id DESC LIMIT 1", (drive,))
            row = cur.fetchone()
        finally:
            conn.close()
        if not row:
            return None
        return {"drive": row[0], "mode": row[1], "started_at": row[2],
                "finished_at": row[3], "files_scanned": row[4],
                "bytes_scanned": row[5], "skipped": row[6]}

    def record_run(self, drive, mode, started_at, files, bytes_, skipped, finished_at=None):
        conn = self.conn_index()
        try:
            cur = conn.execute(
                """INSERT INTO scan_runs (drive, mode, started_at, finished_at,
                   files_scanned, bytes_scanned, skipped) VALUES (?,?,?,?,?,?,?)""",
                (drive, mode, started_at, finished_at, files, bytes_, skipped))
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()

    def finish_run(self, run_id, files=0, bytes_=0, skipped=0):
        conn = self.conn_index()
        try:
            conn.execute(
                "UPDATE scan_runs SET finished_at=?, files_scanned=?, "
                "bytes_scanned=?, skipped=? WHERE id=?",
                (time.time(), files, bytes_, skipped, run_id))
            conn.commit()
        finally:
            conn.close()

    def stats(self):
        conn = self.conn_index()
        try:
            cur = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(size),0) FROM files WHERE is_dir=0")
            n, b = cur.fetchone()
            cur = conn.execute("SELECT COUNT(*) FROM dirs")
            nd = cur.fetchone()[0]
        finally:
            conn.close()
        return {"files": n, "bytes": b, "dirs": nd}

    # ------------------------------------------------ history.db
    def conn_history(self):
        return sqlite3.connect(self.history_path, timeout=30)

    def upsert_snapshot(self, date, drive, total, used, free, cleanable_est):
        conn = self.conn_history()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO daily_snapshot
                   (date, drive, total, used, free, cleanable_est) VALUES (?,?,?,?,?,?)""",
                (date, drive, total, used, free, cleanable_est))
            conn.commit()
        finally:
            conn.close()

    def snapshots(self, drive, days):
        conn = self.conn_history()
        try:
            cur = conn.execute(
                """SELECT date, total, used, free, cleanable_est FROM daily_snapshot
                   WHERE drive=? ORDER BY date DESC LIMIT ?""", (drive, days))
            rows = cur.fetchall()
        finally:
            conn.close()
        rows.reverse()
        return [{"date": r[0], "total": r[1], "used": r[2],
                 "free": r[3], "cleanable_est": r[4]} for r in rows]

    def add_clean_record(self, at, category, count, bytes_, mode, ok_n, fail_n):
        conn = self.conn_history()
        try:
            conn.execute(
                """INSERT INTO clean_history
                   (at, category, count, bytes, mode, ok, fail) VALUES (?,?,?,?,?,?,?)""",
                (at, category, count, bytes_, mode, ok_n, fail_n))
            conn.commit()
        finally:
            conn.close()

    def clean_history(self, limit=100):
        conn = self.conn_history()
        try:
            cur = conn.execute(
                """SELECT id, at, category, count, bytes, mode, ok, fail
                   FROM clean_history ORDER BY id DESC LIMIT ?""", (limit,))
            rows = cur.fetchall()
        finally:
            conn.close()
        return [{"id": r[0], "at": r[1], "category": r[2], "count": r[3],
                 "bytes": r[4], "mode": r[5], "ok": r[6], "fail": r[7]} for r in rows]
