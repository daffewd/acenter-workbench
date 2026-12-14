#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 QMT 增量补 qfq_daily 数据。

策略：
  1. 找出所有股票在 qfq_daily 中的最大日期
  2. 对每只股票，从 QMT 拉取 max_date 之后到今天的日 K 线
  3. 写入 qfq_daily 表（INSERT OR REPLACE，幂等）
  4. 带限流和进度

用法：
  python scripts/qmt_backfill.py              # 增量补全部股票
  python scripts/qmt_backfill.py --top 50     # 只补前 50 只（测试用）
  python scripts/qmt_backfill.py --symbol 600519  # 只补指定股票
"""
import argparse
import sqlite3
import sys
import time
from datetime import datetime, timedelta

# 让脚本能 import 项目内的 core 模块
# 路径按本脚本位置解析（原来硬编码迁移前的 historical 副本，会静默写错库）
import os
_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from core.qmt_client import qmt
from core import qfq_store

DB_PATH = os.path.join(_BACKEND, 'data', 'stock_wealth.db')


def get_all_symbols(conn):
    """获取所有股票代码及名称。"""
    c = conn.cursor()
    c.execute("SELECT symbol, name FROM stock_names WHERE market='A股' ORDER BY symbol")
    return c.fetchall()


def get_symbol_max_date(conn, symbol):
    c = conn.cursor()
    c.execute("SELECT MAX(date) FROM qfq_daily WHERE symbol=?", (symbol,))
    r = c.fetchone()
    return r[0] if r and r[0] else None


def backfill_symbol(conn, symbol, name, qmt_started):
    """补单只股票数据。返回 (n_written, status_msg)。"""
    max_date = get_symbol_max_date(conn, symbol)
    today = datetime.now().strftime("%Y-%m-%d")

    if max_date and max_date >= today:
        return 0, f"已是最新 {max_date}"

    # 从 max_date 次日开始补；若无历史数据则补最近 1 年
    if max_date:
        start_dt = datetime.strptime(max_date, "%Y-%m-%d") + timedelta(days=1)
        start_date = start_dt.strftime("%Y-%m-%d")
    else:
        start_dt = datetime.now() - timedelta(days=365)
        start_date = start_dt.strftime("%Y-%m-%d")

    # 计算需要拉取的天数（自然日，QMT kline 用自然日）
    days = (datetime.now() - start_dt).days + 1
    if days <= 0:
        return 0, "无需补"

    # 调用 QMT 网关拉 K 线
    try:
        if not qmt_started:
            # 如果 QMT 未启动，尝试启动一次
            if not qmt.is_started():
                qmt.start()
                time.sleep(3)
            if not qmt.is_started():
                return 0, f"QMT 未启动: {qmt.last_error()}"
            qmt_started = True

        res = qmt.kline(symbol, days=days)
        if not res or not res.get("ok"):
            return 0, f"QMT 返回失败: {res.get('error') if res else '无响应'}"

        bars = res.get("data", [])
        if not bars:
            return 0, "QMT 返回空"

        # 过滤掉早于 start_date 的数据（QMT days 是自然日，可能多返回）
        bars = [b for b in bars if b["date"] >= start_date]

        # 补 pct_chg（QMT 不返回，用前日收盘价自算）和 adj_factor
        # 需要拿到第一根 bar 的前一日收盘价
        prev_close = None
        if bars:
            first_date = bars[0]["date"]
            c = conn.cursor()
            c.execute("SELECT close FROM qfq_daily WHERE symbol=? AND date < ? ORDER BY date DESC LIMIT 1",
                      (symbol, first_date))
            row = c.fetchone()
            if row:
                prev_close = float(row[0])

        for b in bars:
            close = b["close"]
            if prev_close and prev_close > 0:
                b["pct_chg"] = round((close - prev_close) / prev_close * 100, 4)
            else:
                b["pct_chg"] = None
            b["adj_factor"] = None
            b["source"] = "qmt"
            prev_close = close

        n = qfq_store.upsert_bars(conn, symbol, bars)
        return n, f"补 {n} 行 ({start_date} ~ {today})"
    except Exception as e:
        return 0, f"异常: {e}"


def main():
    parser = argparse.ArgumentParser(description="从 QMT 增量补 qfq_daily 数据")
    parser.add_argument("--top", type=int, default=0, help="只处理前 N 只（测试用）")
    parser.add_argument("--symbol", type=str, default="", help="只补指定股票代码")
    parser.add_argument("--sleep", type=float, default=0.05, help="每只之间睡眠秒数（限流）")
    args = parser.parse_args()

    conn = sqlite3.connect(DB_PATH)

    # 获取要处理的股票列表
    if args.symbol:
        symbols = [(args.symbol, "")]
    else:
        symbols = get_all_symbols(conn)
        if args.top > 0:
            symbols = symbols[:args.top]

    print(f"[INFO] 共 {len(symbols)} 只股票待处理")
    print(f"[INFO] 启动 QMT 网关...")
    if not qmt.is_started():
        qmt.start()
        time.sleep(3)
    if not qmt.is_started():
        print(f"[ERROR] QMT 启动失败: {qmt.last_error()}")
        print("[HINT] 请确认 QMT 客户端已登录，或继续用 zzshare 数据源")
        conn.close()
        return
    print(f"[INFO] QMT 已启动")

    qmt_started = True
    n_ok = n_skip = n_fail = 0
    total_rows = 0
    t0 = time.time()

    for i, (sym, name) in enumerate(symbols, 1):
        n, msg = backfill_symbol(conn, sym, name, qmt_started)
        if n > 0:
            n_ok += 1
            total_rows += n
            print(f"[{i}/{len(symbols)}] {sym} {name}: {msg}")
        elif "已是最新" in msg:
            n_skip += 1
        else:
            n_fail += 1
            if i <= 20 or i % 100 == 0:  # 只打印前 20 个失败和每 100 个一次
                print(f"[{i}/{len(symbols)}] {sym} {name}: 失败 - {msg}")

        if args.sleep > 0:
            time.sleep(args.sleep)

        # 每 200 只打印进度
        if i % 200 == 0:
            elapsed = time.time() - t0
            rate = i / elapsed if elapsed > 0 else 0
            eta = (len(symbols) - i) / rate if rate > 0 else 0
            print(f"--- 进度 {i}/{len(symbols)} ({i/len(symbols)*100:.1f}%) "
                  f"成功 {n_ok} 跳过 {n_skip} 失败 {n_fail} "
                  f"新增 {total_rows} 行 | "
                  f"速率 {rate:.1f}只/s | ETA {eta:.0f}s ---")

    elapsed = time.time() - t0
    print(f"\n[完成] 耗时 {elapsed:.1f}s")
    print(f"  成功: {n_ok} 只（新增 {total_rows} 行）")
    print(f"  跳过: {n_skip} 只（已是最新）")
    print(f"  失败: {n_fail} 只")

    conn.close()


if __name__ == "__main__":
    main()
