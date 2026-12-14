"""qfq_daily 数据层：限速、回填、查询。

只依赖标准库 + requests。zzshare 单次硬限 1000 行，本模块自动分段拉取。
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from typing import Iterable

try:
    import requests  # noqa
except ImportError:
    requests = None

ZZSHARE_BASE = "https://api.zizizaizai.com"
ZZSHARE_TOKEN = os.environ.get(
    "ZZSHARE_TOKEN",
    "70318a7162145a325468cda2fe4211ebeb04ed824f5bb68e07841ca66521cb8f",
)

# zzshare daily() 限速：有 token 600/min = 10 QPS。留 30% buffer。
DEFAULT_QPS = 7.0
# 单次最大返回行数（服务端硬限）
MAX_ROWS_PER_CALL = 1000


class RateLimiter:
    """简单令牌桶（单进程，串行场景够用）。"""

    def __init__(self, qps: float = DEFAULT_QPS):
        self.interval = 1.0 / max(qps, 0.1)
        self.lock = threading.Lock()
        self.next_t = 0.0

    def wait(self):
        with self.lock:
            now = time.time()
            sleep = max(0.0, self.next_t - now)
            self.next_t = max(now, self.next_t) + self.interval
        if sleep > 0:
            time.sleep(sleep)


# ---------- 工具 ----------

def _to_ts_code(symbol: str) -> str:
    """6 位代码 -> zzshare ts_code。逻辑与 app.py:_to_ts_code 保持一致。"""
    s = symbol.strip()
    if s.startswith(("4", "8", "9")) and not s.startswith("6"):
        # 北交所：430/8xx/9xx 段（920/430/830-839 等）
        if s[:3] in ("920", "430") or s.startswith(("83", "87", "88", "82")):
            return f"{s}.BJ"
    if s.startswith("6"):
        return f"{s}.SH"
    if s.startswith(("0", "3")):
        return f"{s}.SZ"
    return f"{s}.SZ"


def _parse_date(d: str) -> datetime:
    if "-" in d:
        return datetime.strptime(d, "%Y-%m-%d")
    return datetime.strptime(d, "%Y%m%d")


def _fmt_compact(dt: datetime) -> str:
    return dt.strftime("%Y%m%d")


def _fmt_iso(d: str) -> str:
    if len(d) == 8 and "-" not in d:
        return f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    return d


# ---------- DB ----------

def upsert_bars(conn: sqlite3.Connection, symbol: str, bars: list[dict]) -> int:
    """将 bars 写入 qfq_daily（INSERT OR REPLACE，幂等）。返回写入行数。"""
    if not bars:
        return 0
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows = [
        (
            symbol,
            b["date"],
            b.get("open"),
            b.get("high"),
            b.get("low"),
            b.get("close"),
            b.get("volume"),
            b.get("amount"),
            b.get("pct_chg"),
            b.get("adj_factor"),
            b.get("source", "zzshare"),
            now_iso,
        )
        for b in bars
    ]
    c = conn.cursor()
    c.executemany(
        """
        INSERT OR REPLACE INTO qfq_daily
        (symbol, date, open, high, low, close, volume, amount, pct_chg,
         adj_factor, source, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    return len(rows)


def get_max_date(conn: sqlite3.Connection, symbol: str) -> str | None:
    c = conn.cursor()
    c.execute("SELECT MAX(date) FROM qfq_daily WHERE symbol=?", (symbol,))
    row = c.fetchone()
    return row[0] if row and row[0] else None


def get_min_date(conn: sqlite3.Connection, symbol: str) -> str | None:
    c = conn.cursor()
    c.execute("SELECT MIN(date) FROM qfq_daily WHERE symbol=?", (symbol,))
    row = c.fetchone()
    return row[0] if row and row[0] else None


def load_bars(conn: sqlite3.Connection, symbol: str,
              start: str | None = None, end: str | None = None) -> list[dict]:
    sql = "SELECT date, open, high, low, close, volume, amount, pct_chg FROM qfq_daily WHERE symbol=?"
    params: list = [symbol]
    if start:
        sql += " AND date>=?"
        params.append(start)
    if end:
        sql += " AND date<=?"
        params.append(end)
    sql += " ORDER BY date ASC"
    c = conn.cursor()
    c.execute(sql, params)
    cols = ["date", "open", "high", "low", "close", "volume", "amount", "pct_chg"]
    return [dict(zip(cols, row)) for row in c.fetchall()]


def load_cross_section(conn: sqlite3.Connection, date: str) -> list[dict]:
    """某一天所有股票的横截面（用于信号日打分）。"""
    c = conn.cursor()
    c.execute(
        "SELECT symbol, open, high, low, close, volume, amount, pct_chg "
        "FROM qfq_daily WHERE date=?",
        (date,),
    )
    cols = ["symbol", "open", "high", "low", "close", "volume", "amount", "pct_chg"]
    return [dict(zip(cols, row)) for row in c.fetchall()]


def count_rows(conn: sqlite3.Connection, symbol: str | None = None) -> int:
    c = conn.cursor()
    if symbol:
        c.execute("SELECT COUNT(*) FROM qfq_daily WHERE symbol=?", (symbol,))
    else:
        c.execute("SELECT COUNT(*) FROM qfq_daily")
    return c.fetchone()[0]


# ---------- zzshare 拉取 ----------

def fetch_qfq_range(symbol: str, start_date: str, end_date: str,
                    limiter: RateLimiter | None = None,
                    timeout: int = 20, max_retries: int = 3) -> list[dict]:
    """从 zzshare 拉前复权日线，自动分段（>1000 行时切片）。

    Args:
        symbol: 6 位代码（无后缀）
        start_date: YYYY-MM-DD 或 YYYYMMDD
        end_date:   YYYY-MM-DD 或 YYYYMMDD
        limiter:    令牌桶，传 None 则不限速（仅测试用）
        timeout:    单次 HTTP 超时
        max_retries: 失败重试次数

    Returns:
        按 date 升序的 bar 列表，每项含 date/open/high/low/close/volume/amount/pct_chg

    Raises:
        RuntimeError: 全部重试均失败时抛出
    """
    if requests is None:
        raise RuntimeError("requests not installed")

    start_dt = _parse_date(start_date)
    end_dt = _parse_date(end_date)
    if start_dt > end_dt:
        return []

    ts_code = _to_ts_code(symbol)
    headers = {"sdk-key": ZZSHARE_TOKEN, "User-Agent": "finacal/1.0"}

    # 切片：单段 ≤ 1450 自然日（约 1000 个交易日）
    seg_days = 1450
    all_bars: list[dict] = []
    seen_dates: set[str] = set()

    seg_start = start_dt
    while seg_start <= end_dt:
        seg_end = min(seg_start + timedelta(days=seg_days - 1), end_dt)

        if limiter:
            limiter.wait()

        klines = _fetch_one_segment(
            ts_code, seg_start, seg_end, headers, timeout, max_retries, symbol
        )
        for item in klines:
            try:
                d_raw = str(item.get("trade_date", ""))
                d = _fmt_iso(d_raw)
                if not d or d in seen_dates:
                    continue
                seen_dates.add(d)
                all_bars.append({
                    "date": d,
                    "open": _f(item.get("open")),
                    "high": _f(item.get("high")),
                    "low": _f(item.get("low")),
                    "close": _f(item.get("close")),
                    "volume": _f(item.get("volume")),
                    "amount": _f(item.get("amount")),
                    "pct_chg": _f(item.get("pct_chg")),
                })
            except (ValueError, TypeError):
                continue

        seg_start = seg_end + timedelta(days=1)

    all_bars.sort(key=lambda x: x["date"])
    # 严格按 [start, end] 截断
    s_iso = _fmt_iso(start_date) if "-" not in start_date else start_date
    e_iso = _fmt_iso(end_date) if "-" not in end_date else end_date
    return [b for b in all_bars if s_iso <= b["date"] <= e_iso]


def _f(v) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (ValueError, TypeError):
        return None


def _fetch_one_segment(ts_code: str, seg_start: datetime, seg_end: datetime,
                       headers: dict, timeout: int, max_retries: int,
                       symbol: str) -> list[dict]:
    last_err: Exception | None = None
    for attempt in range(max_retries):
        try:
            r = requests.get(
                f"{ZZSHARE_BASE}/v3/market/kline/day/{ts_code}",
                params={
                    "get_type": "range",
                    "start_date": _fmt_compact(seg_start),
                    "end_date": _fmt_compact(seg_end),
                    "candle_mode": 0,  # 前复权
                },
                headers=headers,
                timeout=timeout,
            )
            if r.status_code == 429:
                # 限流，指数退避
                time.sleep(2 ** attempt)
                continue
            r.raise_for_status()
            body = r.json() or {}
            data = body.get("data") or {}
            return data.get("list") or []
        except Exception as e:
            last_err = e
            time.sleep(2 ** attempt)
    raise RuntimeError(f"fetch_qfq_range failed for {symbol}: {last_err}")


# ---------- 高层增量回填 ----------

def backfill_symbol(conn: sqlite3.Connection, symbol: str,
                    start_date: str, end_date: str,
                    limiter: RateLimiter,
                    incremental: bool = False) -> dict:
    """回填单只股票从 start 到 end 的缺失区间。

    Args:
        incremental: True 表示这是日常增量刷新，start_date 不作数（调用方传的
            要么是哨兵下界，要么是按全局 MAX(date) 猜的），真正的起点一律按
            这只股票自己的 max_date+1 算；
            False 表示严格按 [start_date, end_date] 拉，用于显式指定历史区间回填。

    Returns:
        {"symbol": str, "fetched": int, "skipped": bool, "error": str | None}
    """
    s_iso = _fmt_iso(start_date) if "-" not in start_date else start_date
    e_iso = _fmt_iso(end_date) if "-" not in end_date else end_date

    local_max = get_max_date(conn, symbol)
    local_min = get_min_date(conn, symbol)

    # 决定实际拉取区间
    fetch_start = s_iso
    if incremental and local_max:
        # 每只股票补到哪儿了，只有它自己的 max_date 知道。这里必须直接取值、
        # 不能只「往后收窄」：调用方按全局 MAX(date)+1 算出的 start_date 对落后的
        # 股票而言已经太晚，取 max(s_iso, local_max+1) 会让它们永远补不上。
        fetch_start = (_parse_date(local_max) + timedelta(days=1)).strftime("%Y-%m-%d")
    elif local_min and local_min <= s_iso and local_max and local_max >= s_iso:
        # 本地已覆盖 start，从 max+1 开始。
        # 注意这条要求 local_min 真的 <= start_date：调用方把 start_date 传成早于库里
        # 任何一天的哨兵值（例如 2005-01-01，而全库最早是 2005-01-04）时它恒假，
        # 收窄就完全不生效，每只都会重拉全部历史。增量刷新请传 incremental=True。
        nxt = (_parse_date(local_max) + timedelta(days=1)).strftime("%Y-%m-%d")
        fetch_start = nxt

    if fetch_start > e_iso:
        return {"symbol": symbol, "fetched": 0, "skipped": True, "error": None}

    try:
        bars = fetch_qfq_range(symbol, fetch_start, e_iso, limiter=limiter)
    except Exception as e:
        return {"symbol": symbol, "fetched": 0, "skipped": False, "error": str(e)}

    n = upsert_bars(conn, symbol, bars)
    return {"symbol": symbol, "fetched": n, "skipped": False, "error": None}


def backfill_universe(conn: sqlite3.Connection, symbols: Iterable[str],
                      start_date: str, end_date: str,
                      qps: float = DEFAULT_QPS,
                      progress_cb=None,
                      pause_after_failures: int = 5,
                      should_cancel=None,
                      incremental: bool = False) -> dict:
    """批量回填。

    Args:
        symbols: 股票代码可迭代对象
        start_date / end_date: YYYY-MM-DD
        qps: 限速（默认 7）
        progress_cb: 可选回调 fn(idx, total, result_dict)
        pause_after_failures: 连续失败 N 次后暂停 30s
        should_cancel: 可选无参回调，返回 True 时在当前 symbol 完成后停止循环
        incremental: 透传给 backfill_symbol；增量刷新必须为 True，否则每只都会
            按 start_date 重拉全部历史（一次 6 个分段请求，全 A 一轮要多打 5 倍请求）

    Returns:
        {"total": int, "ok": int, "skipped": int, "failed": int,
         "errors": list, "cancelled": bool}
    """
    limiter = RateLimiter(qps=qps)
    symbols = list(symbols)
    total = len(symbols)
    ok = skipped = failed = 0
    errors: list[dict] = []
    consec_fail = 0
    cancelled = False

    for i, sym in enumerate(symbols, 1):
        if should_cancel and should_cancel():
            cancelled = True
            break
        res = backfill_symbol(conn, sym, start_date, end_date, limiter,
                              incremental=incremental)
        if res["error"]:
            failed += 1
            consec_fail += 1
            errors.append(res)
            if consec_fail >= pause_after_failures:
                print(f"[qfq] {consec_fail} 连续失败，暂停 30s 后继续...")
                time.sleep(30)
                consec_fail = 0
        else:
            consec_fail = 0
            if res["skipped"]:
                skipped += 1
            else:
                ok += 1
        if progress_cb:
            progress_cb(i, total, res)

    return {
        "total": total,
        "ok": ok,
        "skipped": skipped,
        "failed": failed,
        "errors": errors,
        "cancelled": cancelled,
    }
