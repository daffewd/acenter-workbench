# -*- coding: utf-8 -*-
"""独立脚本：从东财 push2 clist 拉全市场 A 股行业映射，建 stock_industries 表。

数据源（2026-09-17 起）：东方财富 push2 行情列表 f100 字段 = 所属行业板块名，
与东财行情页「行业」列完全一致（如 闽东电力 → 电力行业）。
旧数据源 RPT_F10_BASIC_ORGINFO 的 EM2016 是"大类-中类-小类"口径
（闽东电力 → 公用事业），与东财页面展示不符，已弃用。

建表：stock_industries(symbol, industry, industry_full, updated_at)
  - industry: 东财行业板块名（如"电力行业"）
  - industry_full: 同 industry（保留列以兼容旧结构）
"""
from __future__ import annotations
import os, sys, time, sqlite3, random
import requests

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'stock_wealth.db')
PAGE_SIZE = 100  # push2 clist 单页上限实测 100 条
HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
    'Referer': 'https://quote.eastmoney.com/',
}
URL = 'https://push2delay.eastmoney.com/api/qt/clist/get'
# push2.eastmoney.com 在本网段间歇性拒连（rc=56/000），push2delay 是同源镜像，
# 行业分类是低频静态数据，延迟行情主机完全够用。
FS_A = 'm:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048'  # 沪深京全 A 股

# 实测：requests 无论走代理还是直连都会被 push2 掐断（RemoteDisconnected），
# 本机 curl 能正常返回 → 统一用 subprocess curl 抓取。
import json as _json
import subprocess as _sp
from urllib.parse import urlencode as _urlencode


def fetch_page(page):
    """拉取单页行情列表（f12 代码 / f14 名称 / f100 行业板块），带 3 次重试。"""
    params = _urlencode({
        "pn": page, "pz": PAGE_SIZE, "po": 1, "np": 1,
        "fltt": 2, "invt": 2, "fid": "f12",
        "fs": FS_A, "fields": "f12,f14,f100",
    })
    url = f"{URL}?{params}"
    for attempt in range(3):
        try:
            r = _sp.run(
                ["curl", "-s", "--noproxy", "*", "-m", "25", url,
                 "-H", "Referer: https://quote.eastmoney.com/",
                 "-H", "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64)"],
                capture_output=True, timeout=30)
            if r.returncode == 0 and r.stdout:
                return _json.loads(r.stdout.decode("utf-8", errors="ignore"))
            print(f'  [attempt {attempt+1}] curl rc={r.returncode} '
                  f'{(r.stderr or b"")[:120]!r}')
        except Exception as e:
            print(f'  [attempt {attempt+1}] {e}')
        time.sleep(1.5 + random.random())
    return None


def is_a_stock_code(code):
    """判断是否 A 股代码（6 位数字，主板/创业板/科创板/北交所）。"""
    if not code or len(code) != 6:
        return False
    if not code.isdigit():
        return False
    # 排除 B 股（200/900 开头）和 H 股
    if code.startswith('200') or code.startswith('900'):
        return False
    return True


def fetch_all_industries():
    """拉全市场行情列表，返回 [(symbol, name, industry_full), ...]。"""
    result = []
    page = 1
    total = None
    while True:
        data = fetch_page(page)
        if not data:
            print(f'  第 {page} 页拉取失败，停止')
            break
        d = (data.get("data") or {})
        if total is None:
            total = d.get("count") or 0
            print(f'  东财返回总条数: {total}')
        diff = d.get("diff") or {}
        rows = list(diff.values()) if isinstance(diff, dict) else (diff or [])
        if not rows:
            break
        added = 0
        for row in rows:
            code = str(row.get('f12') or '')
            if not is_a_stock_code(code):
                continue
            name = row.get('f14') or ''
            industry = row.get('f100') or ''
            result.append((code, name, industry))
            added += 1
        print(f'  第 {page} 页: +{added} 条，累计 {len(result)} 条')
        if len(rows) < PAGE_SIZE:
            break
        page += 1
        if total and (page - 1) * PAGE_SIZE >= total:
            break
        time.sleep(0.3 + random.random() * 0.2)
    return result


def build_table(conn, rows):
    """建 stock_industries 表并写入数据。"""
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS stock_industries (
            symbol TEXT PRIMARY KEY,
            name TEXT,
            industry TEXT,
            industry_full TEXT,
            updated_at TEXT
        )
    ''')
    c.execute("DELETE FROM stock_industries")
    now = time.strftime('%Y-%m-%d %H:%M:%S')
    records = []
    for sym, name, full in rows:
        # industry 取 EM2016 第一段（大类）
        industry = full.split('-')[0] if full else None
        records.append((sym, name, industry, full, now))
    c.executemany(
        "INSERT INTO stock_industries (symbol, name, industry, industry_full, updated_at) "
        "VALUES (?, ?, ?, ?, ?)",
        records
    )
    conn.commit()
    c.execute("SELECT COUNT(*) FROM stock_industries")
    print(f'  stock_industries 表已写入 {c.fetchone()[0]} 条')
    # 统计行业分布
    c.execute("SELECT industry, COUNT(*) FROM stock_industries GROUP BY industry ORDER BY COUNT(*) DESC LIMIT 10")
    print('  行业分布 Top 10:')
    for r in c.fetchall():
        print(f'    {r[0]}: {r[1]}')


def main():
    print('=== 1. 从东财 datacenter 拉全市场公司行业映射 ===')
    rows = fetch_all_industries()
    print(f'  共拿到 {len(rows)} 只 A 股的行业')
    if not rows:
        print('  拉取失败，退出')
        return 1
    print('\n=== 2. 建表并写入 stock_industries ===')
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        build_table(conn, rows)
    finally:
        conn.close()
    print('\n完成')
    return 0


if __name__ == '__main__':
    sys.exit(main())
