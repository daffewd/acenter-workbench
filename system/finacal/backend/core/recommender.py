#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
A股推荐股票引擎（多因子打分 + 次日评估 + 因子权重迭代）

数据来源：东方财富 push2 clist 全量快照（盘后 15:35 拉取）
打分流程：过滤 → 因子归一化 → 加权求和 → Top N
评估流程：T+1 用次日 close 计算实际涨幅 → 命中率 + IC → 更新权重
"""

import os
import re
import json
import time
import sqlite3
import math
from datetime import datetime, timedelta

# ─────────────────────────────────
# 因子定义（每个因子返回 0~100 分）
# ─────────────────────────────────
# 各因子初始权重（等权）；运行 N 日后由 evaluate_and_iterate 自动调整
DEFAULT_WEIGHTS = {
    "momentum":      2.0,   # 涨停板策略：接近涨停得分最高（权重加倍）
    "vol_ratio":     1.0,   # 量比适中放大
    "turnover":      1.0,   # 换手率合理（活跃但非过热）
    "amplitude":     1.0,   # 振幅温和
    "value":         1.0,   # PE 合理（剔除高估 / 亏损）
    "liquidity":     1.0,   # 流通市值偏中小盘
    "sector":        1.5,   # 所属板块当日强度（权重略高）
    "trend":         1.5,   # 多头排列（需 ≥20 日历史）
    "breakout":      1.0,   # 接近 20 日新高
}

# ─────────────────────────────────
# 工具：钟形评分函数
# ─────────────────────────────────
def _bell_score(x, lo, peak_lo, peak_hi, hi):
    """分段线性钟形函数：
    x ≤ lo 或 x ≥ hi → 0
    peak_lo ≤ x ≤ peak_hi → 100
    其它区间线性插值
    """
    if x is None or not isinstance(x, (int, float)) or math.isnan(x):
        return 0.0
    if x <= lo or x >= hi:
        return 0.0
    if peak_lo <= x <= peak_hi:
        return 100.0
    if x < peak_lo:
        return (x - lo) / (peak_lo - lo) * 100.0
    return (hi - x) / (hi - peak_hi) * 100.0


def _peak_score(x, lo, peak, hi):
    """单峰三角形（无平顶），更利于区分相近值。"""
    if x is None or not isinstance(x, (int, float)) or math.isnan(x):
        return 0.0
    if x <= lo or x >= hi:
        return 0.0
    if x <= peak:
        return (x - lo) / (peak - lo) * 100.0
    return (hi - x) / (hi - peak) * 100.0


def _clip01(x):
    return max(0.0, min(100.0, float(x)))


# ─────────────────────────────────
# 单只股票因子计算
# ─────────────────────────────────
def calc_factors(row, sector_pct=None, history_closes=None):
    """row: dict from snapshot {symbol,name,price,pct_chg,vol_ratio,turnover_rate,
                                amplitude,pe,circ_mc,sector}
    sector_pct: 该股所在行业当日涨跌幅（可缺）
    history_closes: list[float]，近 N 日（含今日）收盘价（可缺）
    返回 {factor_name: score}"""
    f = {}

    # 1. momentum：涨停板策略，涨停附近都得高分
    pct = row.get("pct_chg") or 0
    sym = row.get("symbol", "")
    is_chinext = sym.startswith(("30", "68", "8", "4"))
    if is_chinext:
        # 创业板/科创板/北交所：涨停 20%
        if pct >= 19.5:
            f["momentum"] = 100.0  # 已涨停或接近涨停，满分
        else:
            f["momentum"] = _bell_score(pct, lo=-5, peak_lo=15, peak_hi=20, hi=22)
    else:
        # 主板：涨停 10%
        if pct >= 9.8:
            f["momentum"] = 100.0  # 已涨停或接近涨停，满分
        else:
            f["momentum"] = _bell_score(pct, lo=-5, peak_lo=7, peak_hi=10, hi=12)

    # 2. vol_ratio：量比 2 最佳；缺失给中性
    vr = row.get("vol_ratio")
    f["vol_ratio"] = 50.0 if vr is None else _peak_score(vr, lo=0.5, peak=2.0, hi=8.0)

    # 3. turnover：换手率 6% 最佳；缺失则用成交额（亿元）作代理，峰值 5 亿
    tr = row.get("turnover_rate")
    if tr is None:
        amt_yi = (row.get("turnover") or 0) / 1e8
        f["turnover"] = _peak_score(amt_yi, lo=0.1, peak=5.0, hi=80.0)
    else:
        f["turnover"] = _peak_score(tr, lo=0.5, peak=6.0, hi=25.0)

    # 4. amplitude：振幅 4% 最佳
    amp = row.get("amplitude") or 0
    f["amplitude"] = _peak_score(amp, lo=0.5, peak=4.0, hi=15.0)

    # 5. value：PE 20 最佳
    pe = row.get("pe")
    if pe is None:
        f["value"] = 50.0
    elif pe <= 0:
        f["value"] = 0.0
    else:
        f["value"] = _peak_score(pe, lo=3, peak=20, hi=100)

    # 6. liquidity：流通市值 100 亿最佳
    cm_raw = row.get("circ_mc")
    if cm_raw is None:
        f["liquidity"] = 50.0
    else:
        cm = cm_raw / 1e8
        f["liquidity"] = _peak_score(cm, lo=10, peak=100, hi=2000)

    # 7. sector：板块当日涨幅 2% 最佳
    if sector_pct is None:
        f["sector"] = 50.0
    else:
        f["sector"] = _peak_score(sector_pct, lo=-3, peak=2, hi=8)

    # 8. trend：多头排列（MA5>MA10>MA20）+ 价格在 MA5 上方
    if history_closes and len(history_closes) >= 20:
        closes = history_closes[-20:]
        ma5 = sum(closes[-5:]) / 5
        ma10 = sum(closes[-10:]) / 10
        ma20 = sum(closes) / 20
        price = closes[-1]
        score = 0.0
        if ma5 > ma10:    score += 35
        if ma10 > ma20:   score += 35
        if price > ma5:   score += 30
        f["trend"] = score
    else:
        f["trend"] = 50.0  # 历史不足时给中性分

    # 9. breakout：当前价相对 20 日最高的位置（≥0.95 加分）
    if history_closes and len(history_closes) >= 20:
        hi20 = max(history_closes[-20:])
        ratio = history_closes[-1] / hi20 if hi20 > 0 else 0
        if ratio >= 0.98:
            f["breakout"] = 100.0
        elif ratio >= 0.90:
            f["breakout"] = (ratio - 0.90) / 0.08 * 100.0
        else:
            f["breakout"] = 0.0
    else:
        f["breakout"] = 50.0

    return f


# ─────────────────────────────────
# 过滤器：剔除不适合推荐的票
# ─────────────────────────────────
def is_eligible(row):
    """返回 (eligible: bool, reason: str)"""
    name = (row.get("name") or "").upper()
    if not name or row.get("price", 0) <= 0:
        return False, "停牌/无价"
    if "ST" in name or "退" in name or "*ST" in name:
        return False, "ST/退市"
    pct = row.get("pct_chg") or 0
    sym = row.get("symbol", "")
    # 已跌停过滤；涨停票保留（赌次日连板）
    is_chinext = sym.startswith(("30", "68", "8", "4"))
    limit_threshold = 19.0 if is_chinext else 9.5
    if pct <= -limit_threshold:
        return False, "已跌停"
    # 流通市值过滤（缺失时跳过该规则）
    cm = row.get("circ_mc")
    if cm is not None:
        cm_yi = cm / 1e8
        if cm_yi < 10:
            return False, "流通市值<10亿"
        if cm_yi > 3000:
            return False, "流通市值>3000亿"
    # 成交额过滤：低于 1000 万视为流动性差（用 turnover 代理）
    amt = row.get("turnover") or 0
    if amt > 0 and amt < 1e7:
        return False, "成交额<1000万"
    # PE 过滤（缺失时跳过）
    pe = row.get("pe")
    if pe is not None:
        if pe <= 0:
            return False, "亏损/无PE"
        if pe > 200:
            return False, "PE过高"
    return True, ""


# ─────────────────────────────────
# 主入口：score_universe
# ─────────────────────────────────
def score_universe(snapshot_rows, sector_map=None, history_map=None, weights=None, top_n=20):
    """
    snapshot_rows: list[dict] 当日全量快照
    sector_map:    {sector_name: sector_pct}
    history_map:   {symbol: [close_t-19, ..., close_t]}（可缺）
    weights:       因子权重 dict
    返回: list[dict] 排序后的 Top N 推荐
    """
    weights = weights or DEFAULT_WEIGHTS
    total_weight = sum(weights.values()) or 1.0
    out = []
    skipped = {}
    for row in snapshot_rows:
        ok, reason = is_eligible(row)
        if not ok:
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        sec = (row.get("sector") or "").strip()
        sector_pct = (sector_map or {}).get(sec)
        hist = (history_map or {}).get(row.get("symbol"))
        factors = calc_factors(row, sector_pct=sector_pct, history_closes=hist)
        score = sum(factors.get(k, 0) * w for k, w in weights.items()) / total_weight
        sym = row.get("symbol", "")
        tag = ""
        if sym.startswith(("30", "68")):
            tag = "创"
        elif sym.startswith(("8", "4")):
            tag = "北"
        out.append({
            "symbol": sym,
            "name": row.get("name"),
            "price": row.get("price"),
            "pct_chg": row.get("pct_chg"),
            "sector": sec,
            "score": round(score, 2),
            "factors": {k: round(v, 1) for k, v in factors.items()},
            "market_tag": tag,
        })
    out.sort(key=lambda x: -x["score"])
    return out[:top_n], skipped


# ─────────────────────────────────
# DB 操作
# ─────────────────────────────────
def ensure_tables(conn):
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS daily_snapshot (
            date TEXT NOT NULL,
            symbol TEXT NOT NULL,
            name TEXT,
            close REAL,
            pct_chg REAL,
            volume REAL,
            turnover REAL,
            turnover_rate REAL,
            vol_ratio REAL,
            amplitude REAL,
            pe REAL,
            pb REAL,
            mkt_cap REAL,
            circ_mc REAL,
            sector TEXT,
            PRIMARY KEY(date, symbol)
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_snapshot_symbol ON daily_snapshot(symbol)')
    c.execute('''
        CREATE TABLE IF NOT EXISTS recommendations (
            date TEXT NOT NULL,             -- 推荐生成日期（T 日）
            predicted_for TEXT NOT NULL,    -- 预测哪一日上涨（T+1）
            symbol TEXT NOT NULL,
            name TEXT,
            rank INTEGER,
            score REAL,
            factors_json TEXT,              -- 各因子分数 JSON
            base_price REAL,                -- 推荐时的价格（T 日 close）
            PRIMARY KEY(date, symbol)
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS recommendation_eval (
            predicted_for TEXT NOT NULL,
            symbol TEXT NOT NULL,
            base_price REAL,
            actual_close REAL,
            actual_pct REAL,
            hit INTEGER,                    -- 1: pct>0, 0: pct<=0
            score REAL,
            eval_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(predicted_for, symbol)
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS factor_weights (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            version TEXT,
            factor_name TEXT,
            weight REAL,
            ic_20d REAL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    # 策略定义表
    c.execute('''
        CREATE TABLE IF NOT EXISTS strategies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT,
            weights_json TEXT,
            filters_json TEXT,
            is_active INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    # 策略推荐表（支持多策略）
    c.execute('''
        CREATE TABLE IF NOT EXISTS strategy_recommendations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            strategy_id INTEGER NOT NULL,
            date TEXT NOT NULL,
            predicted_for TEXT NOT NULL,
            symbol TEXT NOT NULL,
            name TEXT,
            rank INTEGER,
            score REAL,
            factors_json TEXT,
            base_price REAL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(strategy_id, date, symbol)
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_strat_rec_date ON strategy_recommendations(date)')
    c.execute('CREATE INDEX IF NOT EXISTS idx_strat_rec_strategy ON strategy_recommendations(strategy_id)')
    # 策略评估表
    c.execute('''
        CREATE TABLE IF NOT EXISTS strategy_eval (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            strategy_id INTEGER NOT NULL,
            predicted_for TEXT NOT NULL,
            symbol TEXT NOT NULL,
            base_price REAL,
            actual_close REAL,
            actual_pct REAL,
            hit INTEGER,
            score REAL,
            eval_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(strategy_id, predicted_for, symbol)
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_strat_eval_strategy ON strategy_eval(strategy_id)')
    # 策略每日统计表
    c.execute('''
        CREATE TABLE IF NOT EXISTS strategy_daily_stats (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            strategy_id INTEGER NOT NULL,
            date TEXT NOT NULL,
            n_recommended INTEGER,
            n_hits INTEGER,
            hit_rate REAL,
            avg_pct REAL,
            total_return REAL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(strategy_id, date)
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS qfq_daily (
            symbol      TEXT NOT NULL,      -- 6位代码，如 600519
            date        TEXT NOT NULL,      -- YYYY-MM-DD
            open        REAL,
            high        REAL,
            low         REAL,
            close       REAL,
            volume      REAL,               -- 手
            amount      REAL,               -- 元
            pct_chg     REAL,               -- 当日涨跌幅 %
            adj_factor  REAL,               -- 复权因子（留口子）
            source      TEXT DEFAULT 'zzshare',
            updated_at  TEXT,
            PRIMARY KEY(symbol, date)
        )
    ''')
    # 只建 date 单列索引（横截面查询用）。不要再建 (symbol, date)：
    # PRIMARY KEY(symbol, date) 已经自动生成同列的 sqlite_autoindex_qfq_daily_1，
    # 查询计划会直接用它。1556 万行上多维护一棵同列 B-tree，实测写入慢 31%、
    # 库体积多占 15%，收益为零。历史上的 idx_qfq_symbol_date 即属此列冗余。
    c.execute('CREATE INDEX IF NOT EXISTS idx_qfq_date ON qfq_daily(date)')
    c.execute('''
        CREATE TABLE IF NOT EXISTS qfq_date_stats (
            date TEXT PRIMARY KEY,
            n_rows INTEGER NOT NULL,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_qfq_date_stats_n ON qfq_date_stats(n_rows)')
    conn.commit()


def refresh_qfq_date_stats(conn, since_date=None):
    """刷新 qfq_daily 的每日记录数汇总，供策略回测快速筛完整交易日。

    这张表同时是「交易日日历」快表：qfq_daily 有 1556 万行、idx_qfq_date 里
    每个日期重复 5572 次，直接 SELECT DISTINCT date 要遍历全部索引项（全库
    实测 4.4 秒、两年区间 0.47 秒、90 天窗口 76 ms），而查本表同形状只要
    0~2.3 ms。所以它必须保持新鲜，见 ensure_qfq_date_stats。

    Args:
        since_date: 只重算 >= 该日期的部分。日常增量补数只涉及 1~3 天，
            传本次起点即可（实测 0.6 ms）。None 表示全量重建 —— 要扫完
            1556 万行的 date 索引，实测约 2.1 秒，只在首次建表或怀疑口径
            不一致时用。
    """
    c = conn.cursor()
    if since_date:
        c.execute("DELETE FROM qfq_date_stats WHERE date >= ?", (since_date,))
        c.execute('''
            INSERT INTO qfq_date_stats(date, n_rows, updated_at)
            SELECT date, COUNT(*) AS n_rows, CURRENT_TIMESTAMP
            FROM qfq_daily
            WHERE date >= ?
            GROUP BY date
        ''', (since_date,))
    else:
        c.execute("DELETE FROM qfq_date_stats")
        c.execute('''
            INSERT INTO qfq_date_stats(date, n_rows, updated_at)
            SELECT date, COUNT(*) AS n_rows, CURRENT_TIMESTAMP
            FROM qfq_daily
            GROUP BY date
        ''')
    conn.commit()


def ensure_qfq_date_stats(conn):
    """保证日历表可用且新鲜，落后就只补差的那几天。

    原来只在表「完全空」时才重建，于是用 scripts/backfill_qfq.py 补完数后
    日历会停在旧日期 —— 读日历的地方就拿不到最新交易日，比原来的
    SELECT DISTINCT date 更危险。这里改成比对两表的 MAX(date)：
    qfq_daily 的 MAX(date) 走 idx_qfq_date 覆盖索引，实测 0 ms，每次查都付得起。
    """
    c = conn.cursor()
    c.execute("SELECT COUNT(*), MAX(date) FROM qfq_date_stats")
    row = c.fetchone()
    n, stats_max = (row[0] or 0), row[1]
    if not n:
        refresh_qfq_date_stats(conn)
        return
    c.execute("SELECT MAX(date) FROM qfq_daily")
    row = c.fetchone()
    qfq_max = row[0] if row else None
    if qfq_max and (not stats_max or stats_max < qfq_max):
        # 从旧日历的最后一天起重算（用 >= 把那天也覆盖掉：它可能又补进了新股票）
        refresh_qfq_date_stats(conn, since_date=stats_max or qfq_max)


def trading_dates(conn, start=None, end=None):
    """取 [start, end] 内的交易日列表（升序），日历表不可用时回落 qfq_daily。

    不要在 qfq_daily 上 SELECT DISTINCT date：1556 万行、idx_qfq_date 里每个
    日期重复 5572 次，取 distinct 要遍历全部索引项（实测两年区间 468 ms、
    全库 4.4 秒）；qfq_date_stats 只有 5265 行，同形状查询 0.1 ms。

    Args:
        start / end: 闭区间边界，None 表示不限。
    """
    sql_tail, args = "", []
    if start and end:
        sql_tail, args = " WHERE date >= ? AND date <= ?", [start, end]
    elif start:
        sql_tail, args = " WHERE date >= ?", [start]
    elif end:
        sql_tail, args = " WHERE date <= ?", [end]
    try:
        ensure_qfq_date_stats(conn)
        rows = conn.execute(
            "SELECT date FROM qfq_date_stats" + sql_tail + " ORDER BY date ASC",
            args).fetchall()
        if rows or not (start or end):
            return [r[0] for r in rows]
        # 日历非空但区间内一行也没取到，可能是口径落后，走下面回落再确认一次
    except Exception:
        pass
    rows = conn.execute(
        "SELECT DISTINCT date FROM qfq_daily" + sql_tail + " ORDER BY date ASC",
        args).fetchall()
    return [r[0] for r in rows]


def save_snapshot(conn, date_str, rows):
    c = conn.cursor()
    c.execute("DELETE FROM daily_snapshot WHERE date=?", (date_str,))
    c.executemany('''
        INSERT INTO daily_snapshot
        (date, symbol, name, close, pct_chg, volume, turnover, turnover_rate,
         vol_ratio, amplitude, pe, pb, mkt_cap, circ_mc, sector)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', [(date_str, r.get("symbol"), r.get("name"), r.get("price"),
           r.get("pct_chg"), r.get("volume"), r.get("turnover"),
           r.get("turnover_rate"), r.get("vol_ratio"), r.get("amplitude"),
           r.get("pe"), r.get("pb"), r.get("mkt_cap"), r.get("circ_mc"),
           r.get("sector")) for r in rows])
    conn.commit()


def save_recommendations(conn, date_str, predicted_for, recs):
    c = conn.cursor()
    c.execute("DELETE FROM recommendations WHERE date=?", (date_str,))
    c.executemany('''
        INSERT INTO recommendations
        (date, predicted_for, symbol, name, rank, score, factors_json, base_price)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    ''', [(date_str, predicted_for, r["symbol"], r["name"], i + 1,
           r["score"], json.dumps(r["factors"], ensure_ascii=False), r["price"])
          for i, r in enumerate(recs)])
    conn.commit()


def load_history_map(conn, symbols, days=20, end_date=None):
    """加载 symbols 列表的近 days 日 close（含 end_date 当日，若 None 则到最新）。
    SQLite 有 ~999 占位符上限，故分批查询。"""
    if not symbols:
        return {}
    c = conn.cursor()
    out = {}
    BATCH = 500
    for i in range(0, len(symbols), BATCH):
        batch = symbols[i:i + BATCH]
        placeholders = ",".join(["?"] * len(batch))
        if end_date:
            c.execute(f'''SELECT symbol, date, close FROM daily_snapshot
                          WHERE symbol IN ({placeholders}) AND date <= ?
                          ORDER BY symbol, date''', (*batch, end_date))
        else:
            c.execute(f'''SELECT symbol, date, close FROM daily_snapshot
                          WHERE symbol IN ({placeholders})
                          ORDER BY symbol, date''', tuple(batch))
        for row in c.fetchall():
            out.setdefault(row[0], []).append(row[2])
    return {k: v[-days:] for k, v in out.items()}


def get_active_weights(conn):
    """读取最新版本因子权重；表为空则返回默认。"""
    c = conn.cursor()
    c.execute('''SELECT factor_name, weight FROM factor_weights
                 WHERE version=(SELECT version FROM factor_weights
                                ORDER BY updated_at DESC LIMIT 1)''')
    rows = c.fetchall()
    if not rows:
        return dict(DEFAULT_WEIGHTS)
    out = dict(DEFAULT_WEIGHTS)
    for name, w in rows:
        out[name] = w
    return out


# ─────────────────────────────────
# 评估：用 T+1 close 评估 T 日推荐
# ─────────────────────────────────
def evaluate_predictions(conn, predicted_for_date):
    """对 predicted_for_date 这一日的推荐进行评估。
    需要 daily_snapshot 已有 predicted_for_date 当日的快照。"""
    c = conn.cursor()
    c.execute('''SELECT symbol, base_price, score FROM recommendations
                 WHERE predicted_for=?''', (predicted_for_date,))
    recs = c.fetchall()
    if not recs:
        return {"evaluated": 0, "msg": "no recommendations for date"}
    # 取当日实际 close（分批查询避免 SQLite 占位符上限）
    syms = [r[0] for r in recs]
    actual = {}
    BATCH = 500
    for i in range(0, len(syms), BATCH):
        batch = syms[i:i + BATCH]
        placeholders = ",".join(["?"] * len(batch))
        c.execute(f'''SELECT symbol, close FROM daily_snapshot
                      WHERE date=? AND symbol IN ({placeholders})''',
                  (predicted_for_date, *batch))
        for row in c.fetchall():
            actual[row[0]] = row[1]
    rows = []
    hits = 0
    sum_pct = 0.0
    cnt = 0
    for sym, base, score in recs:
        ac = actual.get(sym)
        if ac is None or not base or base <= 0:
            continue
        pct = (ac - base) / base * 100
        hit = 1 if pct > 0 else 0
        hits += hit
        sum_pct += pct
        cnt += 1
        rows.append((predicted_for_date, sym, base, ac, pct, hit, score))
    c.execute("DELETE FROM recommendation_eval WHERE predicted_for=?", (predicted_for_date,))
    c.executemany('''INSERT INTO recommendation_eval
                     (predicted_for, symbol, base_price, actual_close, actual_pct, hit, score)
                     VALUES (?, ?, ?, ?, ?, ?, ?)''', rows)
    conn.commit()
    return {
        "evaluated": cnt,
        "hit_count": hits,
        "hit_rate": round(hits / cnt, 4) if cnt else 0,
        "avg_pct": round(sum_pct / cnt, 4) if cnt else 0,
    }


# ─────────────────────────────────
# 因子权重迭代：基于近 N 日 IC
# ─────────────────────────────────
def _spearman(xs, ys):
    n = len(xs)
    if n < 3:
        return 0.0
    rank = lambda lst: [r for _, r in sorted(((v, i) for i, v in enumerate(lst)))]
    # 计算秩：对 lst 中每个值计算其排名
    def ranks(arr):
        idx = sorted(range(len(arr)), key=lambda i: arr[i])
        out = [0] * len(arr)
        for r, i in enumerate(idx):
            out[i] = r
        return out
    rx, ry = ranks(xs), ranks(ys)
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((rx[i] - mx) * (ry[i] - my) for i in range(n))
    dx = math.sqrt(sum((v - mx) ** 2 for v in rx))
    dy = math.sqrt(sum((v - my) ** 2 for v in ry))
    if dx == 0 or dy == 0:
        return 0.0
    return num / (dx * dy)


def iterate_weights(conn, lookback_days=20):
    """根据近 lookback_days 日推荐与实际涨跌幅的因子 IC 调整权重。
    新权重 = max(0.2, 1 + IC * 5)，归一化保持总权重不变。"""
    c = conn.cursor()
    c.execute('''SELECT r.symbol, r.factors_json, e.actual_pct
                 FROM recommendations r
                 JOIN recommendation_eval e
                   ON r.predicted_for = e.predicted_for AND r.symbol = e.symbol
                 WHERE date(r.predicted_for) >= date('now', ?)''',
              (f'-{lookback_days} days',))
    rows = c.fetchall()
    if len(rows) < 10:
        return {"msg": "样本不足", "n": len(rows)}
    factor_data = {}  # name -> ([scores], [actual_pct])
    actuals = []
    for sym, fj, pct in rows:
        try:
            fmap = json.loads(fj or "{}")
        except Exception:
            continue
        actuals.append(pct)
        for fname, fscore in fmap.items():
            factor_data.setdefault(fname, ([], []))
            factor_data[fname][0].append(fscore)
            factor_data[fname][1].append(pct)
    ics = {}
    for fname, (xs, ys) in factor_data.items():
        ics[fname] = _spearman(xs, ys)
    # 转换为权重
    new_w = {}
    for fname in DEFAULT_WEIGHTS:
        ic = ics.get(fname, 0.0)
        new_w[fname] = max(0.2, 1.0 + ic * 5.0)
    # 写库
    version = datetime.now().strftime("v%Y%m%d_%H%M")
    c.execute("DELETE FROM factor_weights WHERE version=?", (version,))
    for fname, w in new_w.items():
        c.execute('''INSERT INTO factor_weights(version, factor_name, weight, ic_20d)
                     VALUES (?, ?, ?, ?)''', (version, fname, w, ics.get(fname, 0.0)))
    conn.commit()
    return {"version": version, "ics": {k: round(v, 4) for k, v in ics.items()},
            "weights": {k: round(v, 3) for k, v in new_w.items()},
            "n_samples": len(rows)}


# ─────────────────────────────────
# 策略管理
# ─────────────────────────────────
DEFAULT_STRATEGIES = [
    {
        "name": "涨停板策略",
        "description": "【选股逻辑】筛选当日涨幅≥5%的股票，优先推荐接近涨停(9-10%)或已涨停的票，赌次日连板。\n【核心因子】momentum权重×2，涨停附近涨幅得满分；允许涨停票入库。\n【适用场景】追涨行情、市场情绪高涨时。\n【风险提示】高位追涨风险大，涨停票次日可能高开低走。",
        "weights": {
            "momentum": 2.0, "vol_ratio": 1.0, "turnover": 1.0, "amplitude": 1.0,
            "value": 0.5, "liquidity": 1.0, "sector": 1.5, "trend": 1.5, "breakout": 1.0,
        },
        "filters": {"allow_limit_up": True, "min_pct": 5}
    },
    {
        "name": "均衡策略",
        "description": "【选股逻辑】多因子均衡打分，综合考虑涨幅、估值、流动性、趋势等9个因子，无单一因子主导。\n【核心因子】各因子等权，momentum峰值适中；排除已涨停票，避免追高风险。\n【适用场景】稳健投资、震荡市、不确定方向时。\n【风险提示】中庸策略，可能错过极端行情机会。",
        "weights": DEFAULT_WEIGHTS,
        "filters": {"allow_limit_up": False, "min_pct": -3}
    },
    {
        "name": "低吸策略",
        "description": "【选股逻辑】筛选当日调整(涨幅≤3%)但趋势向上的股票，在回调时介入，博取反弹。\n【核心因子】trend权重×2（多头排列加分），momentum权重×0.5（不追涨）；排除涨停票。\n【适用场景】震荡市、回调行情、低吸潜伏。\n【风险提示】趋势可能反转，低吸可能接到飞刀。",
        "weights": {
            "momentum": 0.5, "vol_ratio": 1.5, "turnover": 1.0, "amplitude": 1.5,
            "value": 1.5, "liquidity": 1.0, "sector": 1.0, "trend": 2.0, "breakout": 0.5,
        },
        "filters": {"allow_limit_up": False, "max_pct": 3}
    }
]


# ─────────────────────────────────
# 抓板策略：双轨涨停预测（首板 + 连板）
# ─────────────────────────────────
def _percentile_rank(sorted_vals, x):
    """二分查找 x 在已排序列表中的百分位（0-100，越大越靠前/越高）。"""
    if not sorted_vals or x is None:
        return 50.0
    import bisect
    pos = bisect.bisect_left(sorted_vals, x)
    return pos / len(sorted_vals) * 100.0


def score_catch_board(rows, history_map=None, top_n=20):
    """双轨涨停预测策略。
    rows: 信号日全量快照（含 pct_chg / amplitude / volume / turnover(成交额) / circ_mc / sector）
    history_map: {symbol: [(date, close, volume), ...]} 升序，至少含 60 日历史
    返回 (recs, skipped)
    """
    history_map = history_map or {}

    # 1. 基础股票池过滤
    pool = []
    for r in rows:
        ok, _ = is_eligible(r)
        if not ok:
            continue
        cm = r.get("circ_mc")
        if cm is not None:
            cm_yi = cm / 1e8
            if cm_yi < 20 or cm_yi > 500:
                continue
        sym = r.get("symbol", "")
        # 仅主板/中小板，剔除创/科/北交所（涨停 20%）
        if sym.startswith(("30", "68", "8", "4")):
            continue
        pool.append(r)

    if not pool:
        return [], {"empty_pool": True}

    # 2. 全市场分位准备：用 turnover(成交额) 与 amplitude（缺失给 0）
    turnover_sorted = sorted((r.get("turnover") or 0) for r in pool)
    amp_sorted = sorted((r.get("amplitude") or 0) for r in pool)

    candidates = []
    for r in pool:
        sym = r.get("symbol", "")
        pct = r.get("pct_chg") or 0
        amp = r.get("amplitude") or 0
        amt = r.get("turnover") or 0  # 成交额
        vol_today = r.get("volume") or 0

        amt_pct = _percentile_rank(turnover_sorted, amt)  # 成交额分位（替代换手率分位）
        amp_pct = _percentile_rank(amp_sorted, amp)

        # 历史辅助：closes / volumes
        hist = history_map.get(sym) or []
        # hist 期望为 [(date, close, volume), ...] 升序；兼容只传 close 的 list
        closes, volumes = [], []
        if hist and isinstance(hist[0], (list, tuple)):
            for item in hist:
                closes.append(item[1])
                volumes.append(item[2] if len(item) > 2 else 0)
        else:
            closes = list(hist)

        # 量比 = 今日成交量 / 过去 5 日均量
        vr = 0.0
        if vol_today and len(volumes) >= 6:
            prev5 = volumes[-6:-1]  # 不含信号日
            avg5 = sum(prev5) / 5.0 if prev5 else 0
            if avg5 > 0:
                vr = vol_today / avg5

        cum_5d = None
        if len(closes) >= 6 and closes[-6] > 0:
            cum_5d = (closes[-1] - closes[-6]) / closes[-6] * 100.0
        ma60_dev = None
        if len(closes) >= 60:
            ma60 = sum(closes[-60:]) / 60.0
            if ma60 > 0:
                ma60_dev = (closes[-1] - ma60) / ma60 * 100.0
        # 连板高度
        board_height = 0
        if pct >= 9.5:
            board_height = 1
            for i in range(len(closes) - 1, 0, -1):
                prev, cur = closes[i - 1], closes[i]
                if prev <= 0:
                    break
                day_pct = (cur - prev) / prev * 100.0
                if day_pct >= 9.5 and i != len(closes) - 1:
                    board_height += 1
                elif i != len(closes) - 1:
                    break

        # ── 连板模式 ──
        if pct >= 9.5:
            if board_height > 3:
                continue
            if vr and vr < 1.5:
                continue
            if amt_pct < 70:
                continue
            score = 0.5 * amt_pct + 0.3 * min(vr / 5.0 * 100, 100) + 0.2 * amp_pct
            if board_height <= 1:
                score += 5
            candidates.append({
                "symbol": sym, "name": r.get("name"),
                "price": r.get("price") or r.get("close"),
                "pct_chg": pct, "sector": (r.get("sector") or "").strip(),
                "score": round(score, 2),
                "factors": {
                    "mode": "连板",
                    "amt_pct": round(amt_pct, 1),
                    "amp_pct": round(amp_pct, 1),
                    "vol_ratio": round(vr, 2),
                    "board_height": board_height,
                },
                "market_tag": "",
            })
            continue

        # ── 首板模式 ──
        if 3.0 <= pct < 9.5:
            if vr and vr < 1.8:
                continue
            if amt_pct < 80:
                continue
            if not (15 <= amp_pct <= 60):
                continue
            if cum_5d is not None and cum_5d > 15:
                continue
            if ma60_dev is not None and not (-5 <= ma60_dev <= 10):
                continue
            amp_centered = max(0.0, 100.0 - abs(amp_pct - 37.5) * 2)
            score = 0.5 * amt_pct + 0.3 * min(vr / 5.0 * 100, 100) + 0.2 * amp_centered
            candidates.append({
                "symbol": sym, "name": r.get("name"),
                "price": r.get("price") or r.get("close"),
                "pct_chg": pct, "sector": (r.get("sector") or "").strip(),
                "score": round(score, 2),
                "factors": {
                    "mode": "首板",
                    "amt_pct": round(amt_pct, 1),
                    "amp_pct": round(amp_pct, 1),
                    "vol_ratio": round(vr, 2),
                    "cum_5d": round(cum_5d, 2) if cum_5d is not None else None,
                    "ma60_dev": round(ma60_dev, 2) if ma60_dev is not None else None,
                },
                "market_tag": "",
            })

    candidates.sort(key=lambda x: -x["score"])
    skipped = {"pool": len(pool), "candidates": len(candidates)}
    return candidates[:top_n], skipped


def load_catch_board_history(conn, symbols, days=60, end_date=None):
    """加载 catch_board 所需历史：返回 {sym: [(date, close, volume), ...]} 升序。"""
    if not symbols:
        return {}
    out = {}
    BATCH = 500
    c = conn.cursor()
    for i in range(0, len(symbols), BATCH):
        batch = symbols[i:i + BATCH]
        placeholders = ",".join(["?"] * len(batch))
        if end_date:
            c.execute(f'''SELECT symbol, date, close, volume FROM daily_snapshot
                          WHERE symbol IN ({placeholders}) AND date <= ?
                          ORDER BY symbol, date''', (*batch, end_date))
        else:
            c.execute(f'''SELECT symbol, date, close, volume FROM daily_snapshot
                          WHERE symbol IN ({placeholders})
                          ORDER BY symbol, date''', tuple(batch))
        for sym, d, cl, vol in c.fetchall():
            out.setdefault(sym, []).append((d, cl, vol))
    return {k: v[-days:] for k, v in out.items()}


def init_default_strategies(conn):
    """初始化默认策略"""
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM strategies")
    if c.fetchone()[0] > 0:
        return
    for s in DEFAULT_STRATEGIES:
        c.execute('''INSERT INTO strategies(name, description, weights_json, filters_json, is_active)
                     VALUES (?, ?, ?, ?, 1)''',
                  (s["name"], s["description"], json.dumps(s["weights"]), json.dumps(s["filters"])))
    conn.commit()


def list_strategies(conn):
    """获取所有策略列表"""
    c = conn.cursor()
    c.execute('''SELECT id, name, description, weights_json, filters_json, is_active, created_at, updated_at
                 FROM strategies ORDER BY id''')
    out = []
    for r in c.fetchall():
        out.append({
            "id": r[0], "name": r[1], "description": r[2],
            "weights": json.loads(r[3] or "{}"),
            "filters": json.loads(r[4] or "{}"),
            "is_active": r[5], "created_at": r[6], "updated_at": r[7]
        })
    return out


def get_strategy(conn, strategy_id):
    """获取单个策略"""
    c = conn.cursor()
    c.execute('''SELECT id, name, description, weights_json, filters_json, is_active
                 FROM strategies WHERE id=?''', (strategy_id,))
    r = c.fetchone()
    if not r:
        return None
    return {
        "id": r[0], "name": r[1], "description": r[2],
        "weights": json.loads(r[3] or "{}"),
        "filters": json.loads(r[4] or "{}"),
        "is_active": r[5]
    }


def save_strategy_recommendations(conn, strategy_id, date_str, predicted_for, recs):
    """保存策略推荐结果"""
    c = conn.cursor()
    c.execute("DELETE FROM strategy_recommendations WHERE strategy_id=? AND date=?", (strategy_id, date_str))
    c.executemany('''
        INSERT INTO strategy_recommendations
        (strategy_id, date, predicted_for, symbol, name, rank, score, factors_json, base_price)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', [(strategy_id, date_str, predicted_for, r["symbol"], r.get("name"), i + 1,
           r["score"], json.dumps(r.get("factors", {}), ensure_ascii=False), r.get("price"))
          for i, r in enumerate(recs)])
    conn.commit()


def get_strategy_recommendations(conn, strategy_id, date_str=None):
    """获取策略推荐结果"""
    c = conn.cursor()
    if date_str:
        c.execute('''SELECT date, predicted_for, symbol, name, rank, score, factors_json, base_price
                     FROM strategy_recommendations 
                     WHERE strategy_id=? AND date=? ORDER BY rank''', (strategy_id, date_str))
    else:
        c.execute('''SELECT date, predicted_for, symbol, name, rank, score, factors_json, base_price
                     FROM strategy_recommendations 
                     WHERE strategy_id=? ORDER BY date DESC, rank LIMIT 100''', (strategy_id,))
    items = []
    for r in c.fetchall():
        items.append({
            "date": r[0], "predicted_for": r[1], "symbol": r[2], "name": r[3],
            "rank": r[4], "score": r[5], "factors": json.loads(r[6] or "{}"), "base_price": r[7]
        })
    return items


def evaluate_strategy_predictions(conn, strategy_id, predicted_for_date):
    """评估策略推荐"""
    c = conn.cursor()
    c.execute('''SELECT symbol, base_price, score FROM strategy_recommendations
                 WHERE strategy_id=? AND predicted_for=?''', (strategy_id, predicted_for_date))
    recs = c.fetchall()
    if not recs:
        return {"evaluated": 0, "msg": "no recommendations"}
    syms = [r[0] for r in recs]
    actual = {}
    BATCH = 500
    for i in range(0, len(syms), BATCH):
        batch = syms[i:i + BATCH]
        placeholders = ",".join(["?"] * len(batch))
        c.execute(f'''SELECT symbol, close FROM daily_snapshot
                      WHERE date=? AND symbol IN ({placeholders})''',
                  (predicted_for_date, *batch))
        for row in c.fetchall():
            actual[row[0]] = row[1]
    rows = []
    hits = 0
    sum_pct = 0.0
    cnt = 0
    for sym, base, score in recs:
        ac = actual.get(sym)
        if ac is None or not base or base <= 0:
            continue
        pct = (ac - base) / base * 100
        hit = 1 if pct > 0 else 0
        hits += hit
        sum_pct += pct
        cnt += 1
        rows.append((strategy_id, predicted_for_date, sym, base, ac, pct, hit, score))
    c.execute("DELETE FROM strategy_eval WHERE strategy_id=? AND predicted_for=?", (strategy_id, predicted_for_date))
    c.executemany('''INSERT INTO strategy_eval
                     (strategy_id, predicted_for, symbol, base_price, actual_close, actual_pct, hit, score)
                     VALUES (?, ?, ?, ?, ?, ?, ?, ?)''', rows)
    conn.commit()
    # 更新每日统计
    if cnt > 0:
        c.execute('''INSERT OR REPLACE INTO strategy_daily_stats
                     (strategy_id, date, n_recommended, n_hits, hit_rate, avg_pct, total_return)
                     VALUES (?, ?, ?, ?, ?, ?, ?)''',
                  (strategy_id, predicted_for_date, cnt, hits, hits/cnt, sum_pct/cnt, sum_pct))
        conn.commit()
    return {
        "evaluated": cnt, "hit_count": hits,
        "hit_rate": round(hits / cnt, 4) if cnt else 0,
        "avg_pct": round(sum_pct / cnt, 4) if cnt else 0
    }


def get_strategy_stats(conn, strategy_id, days=30):
    """获取策略统计数据"""
    c = conn.cursor()
    c.execute('''SELECT date, n_recommended, n_hits, hit_rate, avg_pct, total_return
                 FROM strategy_daily_stats
                 WHERE strategy_id=? AND date >= date('now', ?)
                 ORDER BY date DESC''', (strategy_id, f'-{days} days'))
    daily = []
    total_hits = 0
    total_cnt = 0
    total_return = 0.0
    for r in c.fetchall():
        daily.append({
            "date": r[0], "n_recommended": r[1], "n_hits": r[2],
            "hit_rate": r[3], "avg_pct": r[4], "total_return": r[5]
        })
        total_hits += r[2] or 0
        total_cnt += r[1] or 0
        total_return += r[5] or 0
    return {
        "strategy_id": strategy_id,
        "total_trades": total_cnt,
        "total_hits": total_hits,
        "overall_hit_rate": round(total_hits / total_cnt, 4) if total_cnt else 0,
        "total_return": round(total_return, 4),
        "daily": daily
    }
