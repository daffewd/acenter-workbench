#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从东财拉所有 A 股所属行业，回填 daily_snapshot.sector 字段。

数据源：东方财富 push2.eastmoney.com 个股列表接口
  - fs=m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048  沪深 A 股 + 北交所
  - fields=f12(代码),f14(名称),f100(所属行业)

回填策略：
  1. 拉全市场股票 → 行业映射 {symbol: industry}
  2. 对 daily_snapshot 表里 sector 为空或 NULL 的记录，按 symbol 匹配后 UPDATE

用法：
  python scripts/backfill_sectors.py            # 一次性回填全表
  python scripts/backfill_sectors.py --date 20260724  # 仅回填某日

注意：东财对 IP 限流较严，本脚本已内置 1.1s 间隔。若被封请稍后重试。
"""
from __future__ import annotations
import os
import sys
import sqlite3
import time

# 让脚本能直接 import 项目内 core 模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.data_service import fetch_eastmoney

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'stock_wealth.db')

# 东财全 A 股 fs（沪深主板 + 创业板 + 科创板 + 北交所）
FS_ALL_A = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
PAGE_SIZE = 100  # 每页拉 100 条，东财单页上限 ~5000，小页避免被限


def fetch_all_stocks_industry():
    """拉全市场 A 股的所属行业，返回 {symbol: industry_name}。"""
    sym_to_industry = {}
    page = 1
    total = None
    while True:
        data = fetch_eastmoney(
            "https://push2.eastmoney.com/api/qt/clist/get",
            {
                "pn": page, "pz": PAGE_SIZE, "po": 1, "np": 1,
                "fltt": 2, "invt": 2, "fs": FS_ALL_A,
                "fields": "f12,f14,f100",
            },
            timeout=20,
        )
        if not data:
            print(f'  [WARN] 第 {page} 页拉取失败，跳过')
            # 失败时多等一会儿再继续
            time.sleep(3)
            if page > 1:
                # 已经拉到一些数据，但下一页失败：可能是被限流，退出
                break
            page += 1
            if page > 3:
                break
            continue

        d = data.get("data") or {}
        if total is None:
            total = d.get("total") or 0
            print(f'  东财返回总条数: {total}')

        raw = d.get("diff") or []
        items = list(raw.values()) if isinstance(raw, dict) else raw
        if not items:
            break

        for it in items:
            sym = it.get('f12')
            industry = it.get('f100')
            if sym and industry:
                sym_to_industry[sym] = industry

        print(f'  第 {page} 页: +{len(items)} 条，累计 {len(sym_to_industry)} 条有行业')
        if len(items) < PAGE_SIZE:
            break
        page += 1
        if total and len(sym_to_industry) >= total:
            break
    return sym_to_industry


def backfill(conn, sym_to_industry, only_date=None):
    """回填 daily_snapshot.sector。
    
    Args:
        only_date: 若指定（格式 YYYYMMDD），仅回填该日；否则回填全表。
    """
    c = conn.cursor()
    if only_date:
        c.execute("SELECT COUNT(*) FROM daily_snapshot WHERE date=? AND (sector IS NULL OR sector='')", (only_date,))
        n_empty = c.fetchone()[0]
        print(f'\n回填日期 {only_date}: 待回填 {n_empty} 条')
    else:
        c.execute("SELECT COUNT(*) FROM daily_snapshot WHERE sector IS NULL OR sector=''")
        n_empty = c.fetchone()[0]
        print(f'\n回填全表: 待回填 {n_empty} 条')

    if n_empty == 0:
        print('  无需回填')
        return 0

    # 批量 UPDATE：构建 CASE WHEN
    # SQLite 占位符上限 999，分批处理
    updated = 0
    items = list(sym_to_industry.items())
    BATCH = 400  # 每批 400 个 symbol（约 800 占位符）
    for i in range(0, len(items), BATCH):
        batch = items[i:i + BATCH]
        # 用 CASE WHEN symbol=? THEN ? ... END
        case_when = "CASE symbol " + " ".join("WHEN ? THEN ?" for _ in batch) + " END"
        syms = [s for s, _ in batch]
        vals = [v for _, v in batch]
        params = vals + syms
        if only_date:
            sql = f"UPDATE daily_snapshot SET sector={case_when} WHERE date=? AND (sector IS NULL OR sector='')"
            params.append(only_date)
        else:
            sql = f"UPDATE daily_snapshot SET sector={case_when} WHERE (sector IS NULL OR sector='') AND symbol IN ({','.join('?' * len(syms))})"
            params = params + syms
        c.execute(sql, params)
        updated += c.rowcount
        conn.commit()
        print(f'  批次 {i // BATCH + 1}: 累计更新 {updated} 条')
    return updated


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', help='仅回填该日（YYYYMMDD 格式，如 20260724）')
    args = ap.parse_args()

    print('=== 1. 从东财拉全市场股票行业映射 ===')
    sym_map = fetch_all_stocks_industry()
    print(f'  共拿到 {len(sym_map)} 只股票的行业')

    if not sym_map:
        print('  拉取失败（可能东财限流），稍后再试')
        return 1

    print('\n=== 2. 回填 daily_snapshot.sector ===')
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        n = backfill(conn, sym_map, only_date=args.date)
        print(f'\n完成：共回填 {n} 条记录')
    finally:
        conn.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
