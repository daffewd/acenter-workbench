# -*- coding: utf-8 -*-
"""一次性补齐 stock_names 名称表，并回填历史预测记录里空白的股票名称。

运行:
    cd system/finacal/backend && python scripts/sync_stock_names.py

为什么需要:
    stock_names 表从 2026-06-01 建好后再没刷新过，之后上市的新股（如 001232
    嘉立创）在涨停预测表格里名称列一直是空的。本脚本用 zzshare 名册接口
    （~5580 只，比旧表多 50 只）增量补齐，不删旧行。
"""
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
sys.path.insert(0, BACKEND)

from core import stock_name_sync  # noqa: E402

DB = os.path.join(BACKEND, "data", "stock_wealth.db")


def main():
    conn = sqlite3.connect(DB)
    try:
        before = conn.execute("SELECT COUNT(*) FROM stock_names").fetchone()[0]
        res = stock_name_sync.sync_stock_names(conn)
        after = conn.execute("SELECT COUNT(*) FROM stock_names").fetchone()[0]
        filled = stock_name_sync.backfill_prediction_names(conn)
        conn.commit()
        print("[sync_stock_names] 来源=%s 本次写入=%s 只；表内 %s -> %s 行"
              % (res["source"], res["upserted"], before, after))
        print("[sync_stock_names] 回填预测名称 %s 行" % filled)
        # 抽查用户在截图里发现的那只
        row = conn.execute(
            "SELECT symbol, name, updated_at FROM stock_names WHERE symbol='001232'"
        ).fetchone()
        print("[sync_stock_names] 001232 ->", row)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
