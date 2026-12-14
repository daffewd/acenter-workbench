# -*- coding: utf-8 -*-
"""一次性回填美股名册行业（clist f100）+ 生成快照 JSON。

用法：
    python scripts/us_industry_backfill.py [--force-snapshot]

背景：2026-11-20 美股 tab 对齐 A股（热门板块/明日推荐/板块气泡）需要全市场
行业 + 快照数据。日常路径是 sync_daily_snapshot（每日美收盘后自动），本脚本
用于首次回填，避免等定时任务。幂等：重复跑只是多一轮 clist 全量翻页（~140 请求，
受 1.05s 节流约束约 2.5 分钟）。
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core.us_market as us


def fetch_page_retry(page, tries=4):
    """东财 clist 会间歇性回 0 字节（HTTP 200 但空 body），必须重试。"""
    for i in range(tries):
        items, total = us.fetch_us_page(page, 100, sort="amount")
        if items:
            return items, total
        print(f"  page {page} 空响应，第 {i + 1} 次重试…", flush=True)
        time.sleep(1.5 * (i + 1))
    return [], 0


def main():
    items_all, page, total = [], 1, 0
    t0 = time.time()
    while page <= 300:
        t = time.time()
        items, total = fetch_page_retry(page)
        if not items:
            print(f"page {page} 连续 4 次空响应，中断（已拿到 {len(items_all)} 只）", flush=True)
            break
        items_all.extend(items)
        got = len(items_all)
        dt = time.time() - t
        if got >= (total or 0) or len(items) < 100:
            break
        print(f"page {page}: +{len(items)} (累计 {got}/{total}, {dt:.1f}s)", flush=True)
        page += 1
        time.sleep(max(0, 1.05 - dt))
    print(f"共 {len(items_all)} 只（接口 total={total}），耗时 {time.time()-t0:.0f}s")
    if not items_all:
        print("clist 拉取为空（网络/接口异常），退出", file=sys.stderr)
        sys.exit(1)
    conn = us.open_db()
    us.ensure_tables(conn)          # 老库补 industry 列（ALTER），否则下面 upsert 会报错
    n = us.upsert_stock_names(conn, items_all)
    conn.commit()                   # 🔴 必须提交：sqlite3 默认不开 autocommit，漏了等于白跑
    print(f"名册 upsert（含行业）: {n} 行")
    ok = us.save_snapshot(items_all)
    print(f"快照落盘: {'ok' if ok else 'FAIL'} → {us._SNAP_PATH}")
    agg = us.sector_aggregate()
    print(f"板块聚合: {len(agg['sectors'])} 个行业")
    for s in agg["sectors"][:10]:
        print(f"  #{s['rank']} {s['name']}: {s['pct']}% up/down {s['up']}/{s['down']} "
              f"成交 {s['turnover']/1e8:.0f}亿 领涨 {s['leader_name']}")


if __name__ == "__main__":
    main()
