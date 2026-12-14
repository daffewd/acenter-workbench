# -*- coding: utf-8 -*-
"""数据拉取任务执行历史（独立小库 backend/data/task_history.db，避免动 4.4GB 主库）。

表 task_runs：一次任务执行 = 一行。
  job_id     任务标识（daily_snapshot / qfq_daily_refresh / repair）
  trigger    触发方式（schedule 定时 / manual 手动）
  started_at 开始时间 ISO
  finished_at 结束时间 ISO（NULL=异常未落）
  status     running / ok / fail / skipped_* / cancelled / interrupted
  rows       写入行数或覆盖股票数
  message    结果摘要（错误信息截断）

全部接口内部吞异常：历史记录失败绝不能影响任务本身。
"""
import os
import sqlite3
import threading
from datetime import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(_HERE, "..", "data", "task_history.db")

_lock = threading.Lock()


def _conn():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _ensure_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS task_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id TEXT NOT NULL,
        trigger TEXT NOT NULL DEFAULT 'manual',
        started_at TEXT NOT NULL,
        finished_at TEXT,
        status TEXT NOT NULL,
        rows INTEGER DEFAULT 0,
        message TEXT
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_task_runs_started ON task_runs(started_at DESC)")
    conn.commit()


def record(job_id, trigger, started_at, status, rows=0, message=""):
    """写入一条执行记录。任何异常都不外抛。"""
    try:
        with _lock:
            conn = _conn()
            try:
                _ensure_table(conn)
                conn.execute(
                    "INSERT INTO task_runs (job_id, trigger, started_at, finished_at, status, rows, message) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (job_id, trigger, started_at, datetime.now().isoformat(timespec="seconds"),
                     str(status)[:32], int(rows or 0), str(message or "")[:400]))
                # 只保留最近 500 条，防止无限增长
                conn.execute("DELETE FROM task_runs WHERE id NOT IN "
                             "(SELECT id FROM task_runs ORDER BY id DESC LIMIT 500)")
                conn.commit()
            finally:
                conn.close()
    except Exception:
        pass


def record_start(job_id, trigger, started_at, message=""):
    """占一条 status='running' 的记录，返回 row id（失败返回 None）。

    日K补数动辄跑三四个小时，只在结束时落一条历史的话，运行期间界面完全看不出
    它在跑（曾出现定时任务正在补数、任务中心却显示「待执行」的情况）。配合
    finish() 把这行更新成终态；进程被杀时留下的 running 行由 reap_stale() 收尾。
    """
    try:
        with _lock:
            conn = _conn()
            try:
                _ensure_table(conn)
                cur = conn.execute(
                    "INSERT INTO task_runs (job_id, trigger, started_at, finished_at, status, rows, message) "
                    "VALUES (?, ?, ?, NULL, 'running', 0, ?)",
                    (job_id, trigger, started_at, str(message or "")[:400]))
                conn.commit()
                return cur.lastrowid
            finally:
                conn.close()
    except Exception:
        return None


def finish(run_id, status, rows=0, message=""):
    """把 record_start 占的 running 行更新成终态。run_id 为空/行不存在都静默。"""
    if not run_id:
        return
    try:
        with _lock:
            conn = _conn()
            try:
                _ensure_table(conn)
                conn.execute(
                    "UPDATE task_runs SET finished_at=?, status=?, rows=?, message=? WHERE id=?",
                    (datetime.now().isoformat(timespec="seconds"), str(status)[:32],
                     int(rows or 0), str(message or "")[:400], int(run_id)))
                conn.commit()
            finally:
                conn.close()
    except Exception:
        pass


def reap_stale(status="interrupted"):
    """把所有还挂着 running 的历史行标成中断（服务启动时调一次）。

    补数线程是 daemon，进程一停它就没了、finish() 永远不会被调到，那行会一直
    显示「运行中」骗人。返回被收拾的行数。
    """
    try:
        with _lock:
            conn = _conn()
            try:
                _ensure_table(conn)
                cur = conn.execute(
                    "UPDATE task_runs SET finished_at=?, status=?, "
                    "message=COALESCE(message,'')||'（服务重启，任务被中断）' "
                    "WHERE status='running'",
                    (datetime.now().isoformat(timespec="seconds"), str(status)[:32]))
                conn.commit()
                return cur.rowcount or 0
            finally:
                conn.close()
    except Exception:
        return 0


def recent(limit=30, job_id=None):
    """返回最近执行记录（新→旧）。失败返回空列表。"""
    try:
        with _lock:
            conn = _conn()
            try:
                _ensure_table(conn)
                if job_id:
                    cur = conn.execute(
                        "SELECT id, job_id, trigger, started_at, finished_at, status, rows, message "
                        "FROM task_runs WHERE job_id = ? ORDER BY id DESC LIMIT ?",
                        (job_id, int(limit)))
                else:
                    cur = conn.execute(
                        "SELECT id, job_id, trigger, started_at, finished_at, status, rows, message "
                        "FROM task_runs ORDER BY id DESC LIMIT ?", (int(limit),))
                cols = [d[0] for d in cur.description]
                return [dict(zip(cols, r)) for r in cur.fetchall()]
            finally:
                conn.close()
    except Exception:
        return []
