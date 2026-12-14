"""qfq_daily 命令行回填工具。

用法:
    python3 backfill_qfq.py --universe all --start 2024-06-01 --end 2026-06-06
    python3 backfill_qfq.py --universe hs300 --start 2024-01-01
    python3 backfill_qfq.py --symbols 600519,000001,300750 --start 2020-01-01
    python3 backfill_qfq.py --universe all --refresh   # 增量刷新到昨日

参数:
    --universe   all | hs300（默认 hs300）
    --symbols    显式指定股票列表（逗号分隔），优先级高于 --universe
    --start      起始日期 YYYY-MM-DD（默认 2 年前）
    --end        终止日期 YYYY-MM-DD（默认昨日）
    --refresh    增量模式：每只股票只拉本地 max_date 之后的部分
    --qps        请求速率（默认 7，上限 9）
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.qfq_store import backfill_universe, DEFAULT_QPS  # noqa: E402
from core.recommender import ensure_tables, refresh_qfq_date_stats  # noqa: E402

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "stock_wealth.db")


def load_universe(name: str) -> list[str]:
    """加载股票池。

    - hs300: 调用 zzshare 拉 HS300 成分（如失败则回退用 app.py 的 fetch_zzshare_a_stocks 截取）
    - all:   全 A
    """
    # 沿用 app.py 的实现以保证一致
    from app import fetch_a_share_universe  # 延迟 import 避免启动 Flask

    if name == "all":
        rows = fetch_a_share_universe()
        return [r["symbol"] for r in rows if r.get("symbol")]

    if name == "hs300":
        print("[warn] hs300 暂未实现，回退为全 A。如需精确 HS300，请用 --symbols 传入。")
        rows = fetch_a_share_universe()
        return [r["symbol"] for r in rows if r.get("symbol")]

    raise ValueError(f"unknown universe: {name}")


def _print_progress(idx: int, total: int, res: dict, t0: float):
    elapsed = time.time() - t0
    rate = idx / elapsed if elapsed > 0 else 0
    eta = (total - idx) / rate if rate > 0 else 0
    status = "OK" if not res["error"] else f"ERR({res['error'][:40]})"
    if res.get("skipped"):
        status = "SKIP"
    if idx % 20 == 0 or idx == total or res["error"]:
        print(
            f"[{idx}/{total}] {res['symbol']} {status} "
            f"fetched={res['fetched']} elapsed={elapsed:.1f}s eta={eta:.0f}s"
        )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--universe", default="hs300", choices=["all", "hs300"])
    ap.add_argument("--symbols", default=None, help="逗号分隔的股票代码")
    ap.add_argument("--start", default=None, help="起始日期 YYYY-MM-DD")
    ap.add_argument("--end", default=None, help="终止日期 YYYY-MM-DD")
    ap.add_argument("--refresh", action="store_true", help="增量刷新到昨日")
    ap.add_argument("--qps", type=float, default=DEFAULT_QPS)
    args = ap.parse_args()

    today = datetime.now().date()
    end_dt = (today - timedelta(days=1))  # 昨日
    if args.end:
        end_dt = datetime.strptime(args.end, "%Y-%m-%d").date()
    end_str = end_dt.strftime("%Y-%m-%d")

    if args.refresh:
        # 增量模式：start 只是个哨兵下界，真正的起点靠下面传 incremental=True
        # 让 backfill_symbol 按每只股票自己的 max_date+1 收窄。只设哨兵不传
        # incremental 的话收窄条件恒假，每只都会重拉全部历史。
        start_str = "2000-01-01"
    elif args.start:
        start_str = args.start
    else:
        start_dt = end_dt - timedelta(days=730)  # 2 年
        start_str = start_dt.strftime("%Y-%m-%d")

    if args.symbols:
        symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    else:
        print(f"[qfq] 加载 universe={args.universe} ...")
        symbols = load_universe(args.universe)

    if not symbols:
        print("[qfq] universe 为空，退出。")
        return 1

    print(f"[qfq] 共 {len(symbols)} 只 | 区间 {start_str} ~ {end_str} | qps={args.qps}")
    print(f"[qfq] DB={DB_PATH}")

    conn = sqlite3.connect(DB_PATH, timeout=30)
    # 与 routes/qfq.py 的补数连接保持一致：upsert_bars 每只股票 commit 一次，
    # synchronous=FULL 下全 A 一轮就是 5572 次 fsync（实测 16.7 秒）；WAL 模式改
    # NORMAL 只在断电时丢最后几个事务、不会损坏库，实测降到 1.7 秒。
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA cache_size=-262144")   # 256MB（负值单位 KB）
    ensure_tables(conn)

    # 记下日历表末日，补完只重算这几天（全量重扫 1556 万行要 2.1 秒）。
    # 必须在 backfill_universe 之前取：补完再取就拿到新日期了。
    try:
        row = conn.execute("SELECT MAX(date) FROM qfq_date_stats").fetchone()
        cal_since = row[0] if row and row[0] else None
    except sqlite3.Error:
        cal_since = None

    t0 = time.time()
    summary = backfill_universe(
        conn, symbols, start_str, end_str,
        qps=args.qps,
        progress_cb=lambda i, t, r: _print_progress(i, t, r, t0),
        incremental=bool(args.refresh),
    )
    elapsed = time.time() - t0
    print(
        f"\n[qfq] 完成: total={summary['total']} ok={summary['ok']} "
        f"skipped={summary['skipped']} failed={summary['failed']} 耗时={elapsed:.1f}s"
    )
    if summary["errors"]:
        log_path = os.path.join(os.path.dirname(DB_PATH), "qfq_backfill_errors.log")
        with open(log_path, "w", encoding="utf-8") as f:
            for e in summary["errors"]:
                f.write(f"{e['symbol']}\t{e['error']}\n")
        print(f"[qfq] 失败明细已写入 {log_path}")

    # 命令行补数过去不刷日历表，qfq_date_stats 会停在旧日期，而读日历的地方
    # （预测训练窗口、选股预计算构建、数据中心覆盖度）就拿不到最新交易日。
    refresh_qfq_date_stats(conn, since_date=cal_since)
    print(f"[qfq] 日历表 qfq_date_stats 已刷新（since={cal_since or '全量'}）")

    conn.close()
    return 0 if summary["failed"] == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
