# -*- coding: utf-8 -*-
"""一次性补丁：修复 limit_up_predictions.features_json 里的板块字段。

背景：2026-07-15 起 daily_snapshot.sector 一直写空串，导致特征生成时
sector_of 全部落到 '未知'，features_json.sector='未知'、
sector_limit_count 恒为 0 —— 前端预测页「板块」列显示未知，板块效应特征失效。

修复（snapshot sector 已另行回填）：
  1. 对 qfq_daily 做单次窗口扫描（LAG），按 (date, sector) 统计涨停数（>=9.0%，
     与 core.limit_up_predictor._sector_limit_counts 同口径）；
  2. 逐条修正 features_json：sector ← stock_industries（最新东财行业大类），
     sector_limit_count ← 重算的当日板块涨停数。

只处理 predict_date >= 2026-07-15 的行；幂等，可重复执行。
"""
import json
import os
import sqlite3
import sys

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(BACKEND, 'data', 'stock_wealth.db')
START_SNAPSHOT = '2026-07-14'   # 窗口起点（qfq_daily 为横线日期，给 LAG 留一天前值）
START_PRED = '2026-07-15'     # sector 开始写空的日期

def main():
    conn = sqlite3.connect(DB, timeout=120)
    c = conn.cursor()

    # 最新行业映射
    c.execute("SELECT symbol, industry FROM stock_industries")
    industry = {s: i for s, i in c.fetchall() if i}
    print(f'industry map: {len(industry)} 条')

    # 单次窗口扫描重算 每日板块涨停数（date YYYYMMDD）
    print('扫描 qfq_daily 统计板块涨停数…')
    c.execute('''
        WITH t AS (
            SELECT date, symbol, close,
                   LAG(close) OVER (PARTITION BY symbol ORDER BY date) AS prev_c
            FROM qfq_daily WHERE date >= ?
        )
        SELECT REPLACE(t.date, '-', '') AS d, s.sector, COUNT(*)
        FROM t
        JOIN daily_snapshot s ON s.symbol = t.symbol AND s.date = REPLACE(t.date, '-', '')
        WHERE t.prev_c IS NOT NULL AND t.prev_c > 0
          AND (t.close - t.prev_c) / t.prev_c * 100 >= 9.0
          AND s.sector IS NOT NULL AND s.sector != ''
        GROUP BY d, s.sector
    ''', (START_SNAPSHOT,))
    counts = {}
    for d, sec, n in c.fetchall():
        counts.setdefault(d, {})[sec] = n
    print(f'涨停统计覆盖 {len(counts)} 个交易日')

    # 逐条修正 features_json
    c.execute("SELECT rowid, symbol, predict_date, features_json "
              "FROM limit_up_predictions WHERE predict_date >= ? ORDER BY predict_date",
              (START_PRED,))
    rows = c.fetchall()
    print(f'待处理预测行: {len(rows)}')
    fixed_sector = fixed_cnt = 0
    for rowid, sym, pd, fj in rows:
        f = json.loads(fj) if fj else {}
        changed = False
        new_sec = industry.get(sym)
        if new_sec and f.get('sector') != new_sec:
            f['sector'] = new_sec
            fixed_sector += 1
            changed = True
        cnt = counts.get(pd.replace('-', ''), {}).get(f.get('sector') or '', None)
        if cnt is not None and f.get('sector_limit_count') != cnt:
            f['sector_limit_count'] = cnt
            fixed_cnt += 1
            changed = True
        if changed:
            c.execute("UPDATE limit_up_predictions SET features_json=? WHERE rowid=?",
                      (json.dumps(f, ensure_ascii=False), rowid))
    conn.commit()

    # 验证
    c.execute("SELECT COUNT(*) FROM limit_up_predictions WHERE predict_date >= ? "
              "AND (features_json LIKE '%\"sector\": \"未知\"%' OR features_json LIKE '%\"sector\": \"\"%' "
              "OR features_json LIKE '%\"sector\": null%')", (START_PRED,))
    left = c.fetchone()[0]
    print(f'sector 修正 {fixed_sector} 条 / sector_limit_count 修正 {fixed_cnt} 条')
    print(f'剩余未知板块: {left}')
    c.execute("SELECT predict_date, features_json FROM limit_up_predictions "
              "WHERE predict_date >= ? LIMIT 2", ('2026-09-16',))
    for pd, fj in c.fetchall():
        f = json.loads(fj)
        print(pd, f.get('symbol', ''), f.get('sector'), f.get('sector_limit_count'))
    conn.close()

if __name__ == '__main__':
    sys.exit(main())
