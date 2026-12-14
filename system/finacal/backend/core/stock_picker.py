#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""选股策略库 + 全市场回测引擎。

与 paper_strategy.py 的区别：
  - paper_strategy：固定标的池 + 策略选时
  - stock_picker：每个调仓日全市场动态筛选 + 自动买卖

架构：SQL 预筛选
  - 用窗口函数在数据库层完成排名/筛选，避免全市场 K 线加载到内存
  - 每个调仓日只返回命中股票，再下单
  - 无前视偏差：当日决策只用当日及历史数据

4 个选股策略：
  1. momentum_top    动量选股（N 日涨幅 Top K）
  2. oversold_bounce 超跌反弹（RSI<N + 量比放大）
  3. breakout_select 突破选股（创 N 日新高）
  4. limit_up_select 涨停板选股（当日涨停，次日开盘买）
"""
from __future__ import annotations
import json
import math
import sqlite3
from datetime import datetime

# 排除范围：ST、退市、新股（上市不足 N 日）
_EXCLUDE_ST = True


# ════════════════════════════════════════════
# 策略定义
# ════════════════════════════════════════════
STRATEGIES = {
    'momentum_top': {
        'name': '动量选股',
        'desc': '过去 N 日涨幅排名前 K 的股票，等权买入；每 M 日调仓换股。趋势追踪',
        'params': {
            'lookback': {'default': 20, 'min': 5, 'max': 60, 'desc': '动量回看周期（交易日）'},
            'top_k': {'default': 5, 'min': 1, 'max': 20, 'desc': '选股数量'},
            'rebalance_days': {'default': 5, 'min': 1, 'max': 20, 'desc': '调仓间隔（交易日）'},
            'exclude_st': {'default': 1, 'min': 0, 'max': 1, 'desc': '排除 ST 股（1=是 0=否）'},
        },
    },
    'oversold_bounce': {
        'name': '超跌反弹选股',
        'desc': 'RSI(14)<超卖线 且 量比>2 的股票，抄底买入；持有 N 日或止盈卖出。均值回归',
        'params': {
            'rsi_period': {'default': 14, 'min': 5, 'max': 30, 'desc': 'RSI 周期'},
            'rsi_oversold': {'default': 30, 'min': 15, 'max': 45, 'desc': 'RSI 超卖线'},
            'volume_ratio': {'default': 2.0, 'min': 1.0, 'max': 5.0, 'desc': '量比阈值（当日量/N日均量）'},
            'top_k': {'default': 5, 'min': 1, 'max': 20, 'desc': '每日最多买入数'},
            'hold_days': {'default': 5, 'min': 1, 'max': 20, 'desc': '持有天数'},
            'take_profit': {'default': 10, 'min': 3, 'max': 30, 'desc': '止盈线（%）'},
        },
    },
    'breakout_select': {
        'name': '突破选股',
        'desc': '收盘价创 N 日新高的股票，突破买入；跌破 exit_n 日新低卖出。海龟法则',
        'params': {
            'break_n': {'default': 20, 'min': 5, 'max': 60, 'desc': '突破周期（N 日最高）'},
            'exit_n': {'default': 10, 'min': 3, 'max': 30, 'desc': '退出周期（跌破 N 日最低）'},
            'top_k': {'default': 5, 'min': 1, 'max': 20, 'desc': '每日最多买入数'},
            'exclude_st': {'default': 1, 'min': 0, 'max': 1, 'desc': '排除 ST 股'},
        },
    },
    'limit_up_select': {
        'name': '涨停板选股',
        'desc': '当日涨停的股票，次日开盘价买入；次日不涨停卖出，带止损止盈。全市场版抓板',
        'params': {
            'limit_pct': {'default': 9.5, 'min': 4.5, 'max': 19.5, 'desc': '涨停阈值（主板9.5/创业板19.5）'},
            'top_k': {'default': 3, 'min': 1, 'max': 10, 'desc': '每日最多买入数（涨停多时取涨幅最大的）'},
            'hold_days': {'default': 3, 'min': 1, 'max': 10, 'desc': '最大持有天数'},
            'stop_loss_pct': {'default': -5, 'min': -15, 'max': 0, 'desc': '止损线（%）'},
            'take_profit_pct': {'default': 15, 'min': 5, 'max': 50, 'desc': '止盈线（%）'},
        },
    },
}


def list_strategies():
    out = []
    for sid, s in STRATEGIES.items():
        out.append({
            'id': sid, 'name': s['name'], 'desc': s['desc'],
            'params': {k: v for k, v in s['params'].items()},
        })
    return out


# ════════════════════════════════════════════
# SQL 预筛选：每个调仓日返回候选股票
# ════════════════════════════════════════════
def _exclude_st_clause(exclude_st: bool) -> str:
    """ST 排除条件（股票名称含 ST/*ST/退）。"""
    if not exclude_st:
        return ''
    return ("AND s.symbol NOT IN (SELECT symbol FROM stock_names "
            "WHERE name LIKE '%ST%' OR name LIKE '%退%')")


def _trading_days(conn, start_date, end_date):
    """获取区间内所有交易日（从 qfq_daily 取有数据的日期）。"""
    c = conn.cursor()
    c.execute(
        "SELECT DISTINCT date FROM qfq_daily "
        "WHERE date >= ? AND date <= ? ORDER BY date ASC",
        (start_date, end_date),
    )
    return [r[0] for r in c.fetchall()]


def _select_momentum(conn, date, params):
    """动量选股：过去 N 日涨幅排名前 K。

    优先使用预计算表 stock_momentum_daily（10~50 倍提速），
    回退到原始 SQL 窗口函数（兼容首次未构建场景）。
    """
    lookback = int(params.get('lookback', 20))
    top_k = int(params.get('top_k', 5))
    exclude_st = bool(int(params.get('exclude_st', 1)))

    # 映射 lookback 到预计算的 3 个周期之一
    period_map = {5: ('mom_5d', 'rank_5d'),
                  10: ('mom_10d', 'rank_10d'),
                  20: ('mom_20d', 'rank_20d')}
    mom_col, rank_col = period_map.get(lookback, ('mom_20d', 'rank_20d'))

    c = conn.cursor()

    # 检查预计算表是否已建且有该日数据
    c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='stock_momentum_daily'")
    use_cache = c.fetchone() is not None
    if use_cache:
        c.execute('SELECT COUNT(*) FROM stock_momentum_daily WHERE date=?', (date,))
        use_cache = c.fetchone()[0] > 0

    if use_cache:
        # 走预计算表：直接按排名取 top_k
        st_join = ''
        st_filter = ''
        if exclude_st:
            st_join = ("LEFT JOIN stock_names st ON m.symbol = st.symbol "
                       "AND (st.name LIKE '%ST%' OR st.name LIKE '%退%')")
            st_filter = "AND st.symbol IS NULL"
        c.execute(f'''
            SELECT m.symbol, n.name, m.close, m.{mom_col}
            FROM stock_momentum_daily m
            LEFT JOIN stock_names n ON m.symbol = n.symbol
            {st_join}
            WHERE m.date = ? AND m.{rank_col} IS NOT NULL AND m.{rank_col} <= ?
            {st_filter}
            ORDER BY m.{rank_col} ASC
            LIMIT ?
        ''', (date, top_k, top_k))
        result = []
        for r in c.fetchall():
            result.append({
                'symbol': r[0], 'name': r[1] or '', 'close': float(r[2]),
                'pct': round(float(r[3]), 3) if r[3] is not None else 0,
            })
        return result

    # 回退：原始 SQL 窗口函数（首次未构建预计算表时使用）
    sql = f"""
    WITH ranked AS (
        SELECT symbol, date, close,
               ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
        FROM qfq_daily
        WHERE date <= ? AND date >= date(?, ? || ' days')
    ),
    today AS (
        SELECT symbol, close FROM ranked WHERE rn = 1
    ),
    past AS (
        SELECT symbol, close AS past_close FROM ranked WHERE rn = ?
    )
    SELECT t.symbol, n.name, t.close, p.past_close,
           (t.close - p.past_close) / p.past_close * 100 AS pct
    FROM today t
    JOIN past p ON t.symbol = p.symbol
    LEFT JOIN stock_names n ON t.symbol = n.symbol
    WHERE p.past_close > 0
      {('AND t.symbol NOT IN (SELECT symbol FROM stock_names WHERE name LIKE "%ST%" OR name LIKE "%退%")') if exclude_st else ''}
    ORDER BY pct DESC
    LIMIT ?
    """
    c.execute(sql, (date, date, -(lookback * 2), lookback + 1, top_k))
    result = []
    for r in c.fetchall():
        result.append({
            'symbol': r[0], 'name': r[1] or '', 'close': float(r[2]),
            'pct': round(float(r[4]), 3) if r[4] is not None else 0,
        })
    return result


# Wilder 平滑 RSI 的预热长度（交易日）。递推的初始均值权重按 (13/14)^k 衰减：
# k=40 还残留 5.4%，k=200 只剩 3.6e-7。取值必须让回落路径与预计算表算出
# 同一个数，否则「指标表就绪与否」会选出不同的股票。
RSI_WARMUP_BARS = 220

# build_indicator_table 的预热窗口（自然日）。与上面那个常量解决同一个问题，
# 只是一个按 K 线根数算（回落路径）、一个按日历算（构建路径用 SQLite date()）。
# 300 自然日约 200 个交易日，与 RSI_WARMUP_BARS 同量级，两边残留误差都降到
# 1e-7 以下 —— 而表里 rsi_14 只存到小数点后 2 位，所以两条路径算出的值一致。
INDICATOR_WARMUP_DAYS = 300


def _calc_rsi_series(closes, n=14):
    """Wilder 平滑 RSI，返回 closes 最后一根（即所求交易日当天）的值。

    必须与 build_indicator_table 存进 stock_indicator_daily.rsi_14 同口径（那边用
    _calc_rsi_array，也是 Wilder 递推）。原来这里是「前 n 个 delta 的简单均值」
    （Cutler 式），与表里存的根本不是一个指标；叠加调用方给 19 根、这里只用
    前 15 根，算出来的是 date 往前第 5 个交易日的 RSI。两个错叠在一起，实测
    2026-07-16 那天：300750 表里 43.03（不入选）vs 回落算出 27.19（入选），
    600519 差 16.71 点 —— 对 RSI<30 这种阈值筛选是直接翻结果。

    调用方应传足够长的升序历史（>= n + RSI_WARMUP_BARS 根）。历史不够长时值会
    被初始条件污染（同样长度的窗口，起点不同结果能差 1.6 点），但这里故意不加
    长度门槛：表里对新股/短历史股也是拿有多少算多少，两边必须同口径 ——
    宁可两边都偏差一致，也不要一边出值、一边返回 None 把股票默默筛掉。
    """
    if len(closes) <= n:
        return None
    gains = [max(closes[i] - closes[i - 1], 0.0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0.0) for i in range(1, len(closes))]
    avg_gain = sum(gains[:n]) / n
    avg_loss = sum(losses[:n]) / n
    # numpy 版是 for i in range(n, L)：i==n 用初始均值，i>n 用 gains[i-1] 更新；
    # 等价于把 gains[n..L-2] 依次推一遍，所以这里用 gains[i] 跑 i = n..L-2。
    for i in range(n, len(closes) - 1):
        avg_gain = (avg_gain * (n - 1) + gains[i]) / n
        avg_loss = (avg_loss * (n - 1) + losses[i]) / n
    if avg_loss <= 0:
        return 100.0
    return 100 - 100 / (1 + avg_gain / avg_loss)


def _select_oversold(conn, date, params):
    """超跌反弹：RSI<N + 量比>2。

    优先使用预计算表 stock_indicator_daily（10~50 倍提速），
    回退到原始 SQL 窗口函数 + Python RSI 计算。
    """
    rsi_period = int(params.get('rsi_period', 14))
    rsi_oversold = float(params.get('rsi_oversold', 30))
    vol_ratio = float(params.get('volume_ratio', 2.0))
    top_k = int(params.get('top_k', 5))

    c = conn.cursor()

    # 走预计算表
    if _check_indicator_table_ready(conn, date):
        c.execute('''
            SELECT i.symbol, n.name, i.close, i.rsi_14, i.vol_ratio_14
            FROM stock_indicator_daily i
            LEFT JOIN stock_names n ON i.symbol = n.symbol
            LEFT JOIN stock_names st ON i.symbol = st.symbol
                AND (st.name LIKE '%ST%' OR st.name LIKE '%退%')
            WHERE i.date = ?
              AND i.rsi_14 IS NOT NULL AND i.rsi_14 < ?
              AND i.vol_ratio_14 IS NOT NULL AND i.vol_ratio_14 >= ?
              AND i.close < i.avg_close_14
              AND st.symbol IS NULL
            ORDER BY i.vol_ratio_14 DESC
            LIMIT ?
        ''', (date, rsi_oversold, vol_ratio, top_k))
        result = []
        for r in c.fetchall():
            result.append({
                'symbol': r[0], 'name': r[1] or '', 'close': float(r[2]),
                'rsi': round(float(r[3]), 1) if r[3] is not None else 0,
            })
        return result

    # 回退：SQL 粗筛 + Python 精筛 RSI
    sql = f"""
    WITH recent AS (
        SELECT symbol, date, close, volume,
               AVG(volume) OVER (PARTITION BY symbol ORDER BY date DESC ROWS BETWEEN 1 PRECEDING AND {rsi_period} PRECEDING) AS avg_vol,
               AVG(close) OVER (PARTITION BY symbol ORDER BY date DESC ROWS BETWEEN 1 PRECEDING AND {rsi_period} PRECEDING) AS avg_close
        FROM qfq_daily
        WHERE date <= ? AND date >= date(?, ? || ' days')
    )
    SELECT symbol, close, volume, avg_vol, avg_close
    FROM recent
    WHERE date = ?
      AND avg_vol IS NOT NULL AND avg_vol > 0
      AND volume / avg_vol >= ?
      AND close < avg_close
    ORDER BY volume / avg_vol DESC
    LIMIT ?
    """
    c.execute(sql, (date, date, -(rsi_period * 2 + 10), date, vol_ratio, top_k * 5))

    result = []
    for r in c.fetchall():
        sym = r[0]
        close = float(r[1])
        c2 = conn.cursor()
        # 取足够长的历史：Wilder 是递推，原来这里只取 rsi_period+5=19 根、而
        # _calc_rsi_series 又只用前 15 根，算出来的是 date 往前第 5 个交易日的
        # RSI（实测 07-16 那天算的是 07-09）。多取两百多根的开销可以忽略：
        # 这个循环最多跑 top_k*5 只（默认 25 只），且走 (symbol,date) 主键索引。
        c2.execute(
            "SELECT close FROM qfq_daily WHERE symbol=? AND date<=? ORDER BY date DESC LIMIT ?",
            (sym, date, rsi_period + RSI_WARMUP_BARS),
        )
        closes = [float(x[0]) for x in c2.fetchall()][::-1]
        rsi = _calc_rsi_series(closes, rsi_period)
        if rsi is not None and rsi < rsi_oversold:
            result.append({
                'symbol': sym, 'name': '', 'close': close, 'rsi': round(rsi, 1),
            })
        if len(result) >= top_k:
            break
    return result


def _select_breakout(conn, date, params):
    """突破选股：收盘价创 N 日新高。

    优先使用预计算表 stock_indicator_daily（10~50 倍提速），
    回退到原始 SQL 窗口函数。
    """
    break_n = int(params.get('break_n', 20))
    top_k = int(params.get('top_k', 5))
    exclude_st = bool(int(params.get('exclude_st', 1)))

    c = conn.cursor()

    # 走预计算表
    if _check_indicator_table_ready(conn, date):
        # 映射 break_n 到预计算的 5/10/20 三个周期
        col_map = {5: 'max_5', 10: 'max_10', 20: 'max_20'}
        max_col = col_map.get(break_n, 'max_20')
        st_join = ''
        st_filter = ''
        if exclude_st:
            st_join = ("LEFT JOIN stock_names st ON i.symbol = st.symbol "
                       "AND (st.name LIKE '%ST%' OR st.name LIKE '%退%')")
            st_filter = "AND st.symbol IS NULL"
        c.execute(f'''
            SELECT i.symbol, n.name, i.close, i.{max_col}
            FROM stock_indicator_daily i
            LEFT JOIN stock_names n ON i.symbol = n.symbol
            {st_join}
            WHERE i.date = ?
              AND i.{max_col} IS NOT NULL
              AND i.close > i.{max_col}
              AND i.{max_col} > 0
              {st_filter}
            ORDER BY i.close / i.{max_col} DESC
            LIMIT ?
        ''', (date, top_k))
        result = []
        for r in c.fetchall():
            result.append({
                'symbol': r[0], 'name': r[1] or '', 'close': float(r[2]),
                'prev_max': round(float(r[3]), 2) if r[3] else 0,
            })
        return result

    # 回退：原始 SQL 窗口函数
    sql = f"""
    WITH recent AS (
        SELECT symbol, date, close,
               MAX(close) OVER (PARTITION BY symbol ORDER BY date DESC ROWS BETWEEN 1 PRECEDING AND {break_n} PRECEDING) AS prev_max
        FROM qfq_daily
        WHERE date <= ? AND date >= date(?, ? || ' days')
    )
    SELECT r.symbol, n.name, r.close, r.prev_max
    FROM recent r
    LEFT JOIN stock_names n ON r.symbol = n.symbol
    WHERE r.date = ?
      AND r.prev_max IS NOT NULL
      AND r.close > r.prev_max
      {('AND r.symbol NOT IN (SELECT symbol FROM stock_names WHERE name LIKE "%ST%" OR name LIKE "%退%")') if exclude_st else ''}
    ORDER BY r.close / r.prev_max DESC
    LIMIT ?
    """
    c.execute(sql, (date, date, -(break_n * 2 + 10), date, top_k))
    result = []
    for r in c.fetchall():
        result.append({
            'symbol': r[0], 'name': r[1] or '', 'close': float(r[2]),
            'prev_max': round(float(r[3]), 2) if r[3] else 0,
        })
    return result


def _select_limit_up(conn, date, params):
    """涨停板选股：当日涨幅 >= limit_pct 的股票，取涨幅最大的 top_k 只。

    优先使用预计算表 stock_indicator_daily（避免全市场 LAG 窗口函数扫描），
    回退到原始 SQL。
    """
    limit_pct = float(params.get('limit_pct', 9.5))
    top_k = int(params.get('top_k', 3))

    c = conn.cursor()

    # 走预计算表
    if _check_indicator_table_ready(conn, date):
        c.execute('''
            SELECT i.symbol, n.name, i.close, i.open, i.pct_chg
            FROM stock_indicator_daily i
            LEFT JOIN stock_names n ON i.symbol = n.symbol
            LEFT JOIN stock_names st ON i.symbol = st.symbol
                AND (st.name LIKE '%ST%' OR st.name LIKE '%退%')
            WHERE i.date = ?
              AND i.pct_chg IS NOT NULL AND i.pct_chg >= ?
              AND st.symbol IS NULL
            ORDER BY i.pct_chg DESC
            LIMIT ?
        ''', (date, limit_pct, top_k))
        result = []
        for r in c.fetchall():
            result.append({
                'symbol': r[0], 'name': r[1] or '', 'close': float(r[2]),
                'open': float(r[3]), 'pct': round(float(r[4]), 2) if r[4] else 0,
            })
        return result

    # 回退：原始 SQL 窗口函数
    sql = """
    WITH today AS (
        SELECT symbol, date, close, open, high, low, volume,
               LAG(close) OVER (PARTITION BY symbol ORDER BY date) AS prev_close
        FROM qfq_daily
        WHERE date = ? OR date = (
            SELECT MAX(date) FROM qfq_daily WHERE date < ?
        )
    )
    SELECT t.symbol, n.name, t.close, t.open, t.prev_close,
           CASE WHEN t.prev_close IS NOT NULL AND t.prev_close > 0
                THEN (t.close - t.prev_close) / t.prev_close * 100
                ELSE 0 END AS pct
    FROM today t
    LEFT JOIN stock_names n ON t.symbol = n.symbol
    WHERE t.date = ?
      AND t.prev_close IS NOT NULL AND t.prev_close > 0
      AND (t.close - t.prev_close) / t.prev_close * 100 >= ?
    ORDER BY pct DESC
    LIMIT ?
    """
    c.execute(sql, (date, date, date, limit_pct, top_k))
    result = []
    for r in c.fetchall():
        result.append({
            'symbol': r[0], 'name': r[1] or '', 'close': float(r[2]),
            'open': float(r[3]), 'pct': round(float(r[5]), 2) if r[5] else 0,
        })
    return result


_SELECT_FUNCS = {
    'momentum_top': _select_momentum,
    'oversold_bounce': _select_oversold,
    'breakout_select': _select_breakout,
    'limit_up_select': _select_limit_up,
}


# ════════════════════════════════════════════
# 预计算：动量排名表 + 大盘指标缓存
# ════════════════════════════════════════════
def ensure_momentum_table(conn):
    """建 stock_momentum_daily 预计算表（仅建表，不填充）。

    表结构：
      date, symbol, close, mom_5d, mom_10d, mom_20d, rank_5d, rank_10d, rank_20d
    含义：每个交易日每只股票的 5/10/20 日动量百分比 及 当日全市场排名（1=最强）
    """
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS stock_momentum_daily (
            date TEXT NOT NULL,
            symbol TEXT NOT NULL,
            close REAL,
            mom_5d REAL,
            mom_10d REAL,
            mom_20d REAL,
            rank_5d INTEGER,
            rank_10d INTEGER,
            rank_20d INTEGER,
            PRIMARY KEY (date, symbol)
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_momentum_date_rank ON stock_momentum_daily(date, rank_20d)')
    c.execute('CREATE INDEX IF NOT EXISTS idx_momentum_date_rank5 ON stock_momentum_daily(date, rank_5d)')
    c.execute('CREATE INDEX IF NOT EXISTS idx_momentum_date_rank10 ON stock_momentum_daily(date, rank_10d)')
    conn.commit()


def build_momentum_table(conn, start_date=None, end_date=None, progress_cb=None):
    """批量构建动量排名表（一次性回填历史）。

    采用增量式：按交易日推进，每个交易日一次性算出全部股票的 N 日动量。
    一次 SQL 搞定 3 个周期（5/10/20 日），避免重复扫描。
    """
    ensure_momentum_table(conn)
    c = conn.cursor()

    # 已存在的最新日期（增量场景下用作起点）
    c.execute('SELECT MAX(date) FROM stock_momentum_daily')
    last_built = c.fetchone()[0]

    # 先解析区间、再判增量。原来增量条件多写了一个 `start_date and`，而调用方
    # （定时构建、缺省不传日期的 POST）经常不带 start_date —— 短路后跳过增量分支，
    # start_date 被下面的兜底设成 MIN(qfq_daily.date)=2005 年，等于每次全量
    # 重建 21 年。build_indicator_table 的顺序是对的，这里对齐它。
    auto_range = start_date is None and end_date is None
    if start_date is None:
        c.execute('SELECT MIN(date) FROM qfq_daily')
        start_date = c.fetchone()[0]
    if end_date is None:
        c.execute('SELECT MAX(date) FROM qfq_daily')
        end_date = c.fetchone()[0]
    if last_built and last_built >= start_date:
        # 增量：从上次构建的下一天开始
        c.execute("SELECT MIN(date) FROM qfq_daily WHERE date > ?", (last_built,))
        skip_to = c.fetchone()[0]
        if skip_to:
            start_date = skip_to
        elif auto_range:
            # 表已跟到 qfq_daily 最后一天，没有新交易日可建。此时不返回的话
            # start_date 还停在 2005 年，下面会按 5265 个交易日全量重建一遍 ——
            # 挂上每日链式触发后天天踩。显式传区间的调用是有意重算，照旧放行。
            return {'ok': True, 'built': 0, 'msg': f'已是最新（{last_built}）',
                    'dates': (start_date, end_date)}

    # 取待构建的交易日列表：走 qfq_date_stats 日历快表，别在 1556 万行上做 DISTINCT
    from core import recommender
    dates = recommender.trading_dates(conn, start_date, end_date)
    n = len(dates)
    if n == 0:
        return {'ok': True, 'built': 0, 'msg': '无可构建日期'}

    PERIODS = [(5, 'mom_5d', 'rank_5d'),
               (10, 'mom_10d', 'rank_10d'),
               (20, 'mom_20d', 'rank_20d')]

    built = 0
    for i, d in enumerate(dates):
        # 一次性算 3 个周期的动量：每只股票当日 close vs N 日前 close
        rows = []
        for period, mom_col, _ in PERIODS:
            # 用 ROW_NUMBER 取 N 日前收盘（与 _select_momentum 一致）
            c.execute(f'''
                WITH ranked AS (
                    SELECT symbol, close,
                           ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
                    FROM qfq_daily
                    WHERE date <= ? AND date >= date(?, ? || ' days')
                )
                SELECT symbol,
                       MAX(CASE WHEN rn=1 THEN close END) AS today_close,
                       MAX(CASE WHEN rn=? THEN close END) AS past_close
                FROM ranked
                WHERE rn IN (1, ?)
                GROUP BY symbol
                HAVING today_close IS NOT NULL AND past_close IS NOT NULL AND past_close > 0
            ''', (d, d, -(period * 2), period + 1, period + 1))
            rows.append(c.fetchall())

        # 合并 3 个周期到字典：{symbol: {close, mom_5d, mom_10d, mom_20d}}
        sym_map = {}
        for (period, mom_col, _), period_rows in zip(PERIODS, rows):
            for sym, today_close, past_close in period_rows:
                if sym not in sym_map:
                    sym_map[sym] = {'close': float(today_close), mom_col: None}
                pct = (float(today_close) - float(past_close)) / float(past_close) * 100
                sym_map[sym][mom_col] = round(pct, 4)

        # 计算每个周期的排名（仅排非空）
        for period, mom_col, rank_col in PERIODS:
            vals = [(sym, info[mom_col]) for sym, info in sym_map.items() if info.get(mom_col) is not None]
            vals.sort(key=lambda x: -x[1])  # 动量大排前
            for rank, (sym, _) in enumerate(vals, 1):
                sym_map[sym][rank_col] = rank

        # 批量写入
        batch = []
        for sym, info in sym_map.items():
            batch.append((d, sym, info.get('close'),
                          info.get('mom_5d'), info.get('mom_10d'), info.get('mom_20d'),
                          info.get('rank_5d'), info.get('rank_10d'), info.get('rank_20d')))
        c.executemany('''INSERT OR REPLACE INTO stock_momentum_daily
            (date, symbol, close, mom_5d, mom_10d, mom_20d, rank_5d, rank_10d, rank_20d)
            VALUES (?,?,?,?,?,?,?,?,?)''', batch)
        conn.commit()
        built += 1
        if progress_cb and (i % 10 == 0 or i == n - 1):
            progress_cb(int(i / max(n - 1, 1) * 100), f'构建动量表 {i+1}/{n}（{d}）')

    return {'ok': True, 'built': built, 'dates': (start_date, end_date)}


# 大盘择时指标缓存：{date: {'avg_chg': float, 'ma20_avg_chg': float, 'trend': 'up'|'down'}}
_market_trend_cache = {}


def _load_market_trend(conn, end_date, lookback=20):
    """预加载大盘趋势指标（全市场等权平均涨跌幅的 20 日均线）。

    策略：用全市场当日平均涨跌幅替代指数（数据库无指数数据）。
    trend='up'  → 当日 avg_chg >= ma20，可买
    trend='down'→ 当日 avg_chg <  ma20，应空仓
    """
    global _market_trend_cache
    if _market_trend_cache.get(end_date):
        return _market_trend_cache

    c = conn.cursor()
    # 取最近 lookback+5 个交易日的全市场平均涨跌幅
    c.execute('''
        SELECT date, AVG((close - open) / open * 100) AS avg_chg
        FROM qfq_daily
        WHERE date <= ? AND date >= date(?, ? || ' days')
        GROUP BY date
        ORDER BY date ASC
    ''', (end_date, end_date, -((lookback + 10) * 2)))
    rows = c.fetchall()
    if not rows:
        return _market_trend_cache

    closes = [r[1] or 0 for r in rows]
    dates = [r[0] for r in rows]
    for i in range(len(dates)):
        if i < lookback - 1:
            _market_trend_cache[dates[i]] = {
                'avg_chg': closes[i], 'ma20_avg_chg': None, 'trend': 'up'
            }
            continue
        ma = sum(closes[i - lookback + 1:i + 1]) / lookback
        _market_trend_cache[dates[i]] = {
            'avg_chg': closes[i], 'ma20_avg_chg': round(ma, 4),
            'trend': 'up' if closes[i] >= ma else 'down'
        }
    return _market_trend_cache


def _market_trend_at(conn, date_str):
    """查指定日期的大盘趋势，未命中则懒加载。"""
    if date_str not in _market_trend_cache:
        _load_market_trend(conn, date_str)
    info = _market_trend_cache.get(date_str)
    return info['trend'] if info else 'up'


def clear_market_trend_cache():
    """清空大盘趋势缓存（新回测前调用）。"""
    global _market_trend_cache
    _market_trend_cache = {}


# ════════════════════════════════════════════
# 预计算：综合指标表（RSI / 量比 / 突破 / 涨跌幅）
# 供 oversold_bounce / breakout_select / limit_up_select 三个策略共用
# ════════════════════════════════════════════
def ensure_indicator_table(conn):
    """建 stock_indicator_daily 预计算表。

    表结构（每只股票每个交易日一行）：
      date, symbol, close, open, volume,
      pct_chg          当日涨跌幅（相对前日收盘）
      rsi_14           14 日 RSI
      vol_ratio_14     当日量 / 14 日均量
      max_5, max_10, max_20     5/10/20 日最高收盘价（不含当日）
      avg_close_5, avg_close_14 5/14 日均价（不含当日）
    """
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS stock_indicator_daily (
            date TEXT NOT NULL,
            symbol TEXT NOT NULL,
            close REAL,
            open REAL,
            volume REAL,
            pct_chg REAL,
            rsi_14 REAL,
            vol_ratio_14 REAL,
            max_5 REAL,
            max_10 REAL,
            max_20 REAL,
            avg_close_5 REAL,
            avg_close_14 REAL,
            PRIMARY KEY (date, symbol)
        )
    ''')
    # 不要建 (date, symbol)：PRIMARY KEY (date, symbol) 已自动生成同列的
    # sqlite_autoindex_stock_indicator_daily_1，查询计划直接用它。328 万行上
    # 多维护一棵同列 B-tree 只会拖慢写入、多占体积，收益为零。
    c.execute('CREATE INDEX IF NOT EXISTS idx_ind_date_rsi ON stock_indicator_daily(date, rsi_14)')
    c.execute('CREATE INDEX IF NOT EXISTS idx_ind_date_volratio ON stock_indicator_daily(date, vol_ratio_14)')
    c.execute('CREATE INDEX IF NOT EXISTS idx_ind_date_pctchg ON stock_indicator_daily(date, pct_chg)')
    conn.commit()


def _calc_rsi_array(closes, n=14):
    """向量化 RSI 计算（输入 numpy array，返回 numpy array，前面 n 个为 NaN）。"""
    import numpy as np
    if len(closes) <= n:
        return np.array([np.nan] * len(closes))
    deltas = np.diff(closes)
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    # 第一个 RSI 值在第 n 个位置（索引 n）
    out = np.full(len(closes), np.nan)
    # 初始平均：前 n 个 delta 的均值
    avg_gain = gains[:n].mean()
    avg_loss = losses[:n].mean()
    rsis = []
    # Wilder 平滑
    for i in range(n, len(closes)):
        if i == n:
            ag = avg_gain
            al = avg_loss
        else:
            ag = (ag * (n - 1) + gains[i - 1]) / n
            al = (al * (n - 1) + losses[i - 1]) / n
        rs = ag / al if al > 0 else float('inf')
        rsis.append(100 - 100 / (1 + rs) if al > 0 else 100.0)
    out[n:] = rsis
    return out


def build_indicator_table(conn, start_date=None, end_date=None, progress_cb=None,
                          force=False):
    """批量构建综合指标表（按 symbol 分组，每只股票一次拉全部 K 线）。

    比 SQL 窗口函数快 10~50 倍：
      - 5532 只股票 × 613 天 ≈ 338 万行
      - 每只股票只查一次 SQL，Python 用 numpy 滚动计算

    Args:
        force: True 时跳过「按 last_built 推后起点」的增量逻辑，严格按给定区间
            重算。改了 RSI 预热窗口、或发现历史值算错了需要重建时用这个；
            不加它的话显式传的 start_date 会被下面的增量分支悄悄推后到
            last_built+1，看上去跑了、实际什么都没重算。写入是
            INSERT OR REPLACE，重算同一区间只会用新值覆盖旧值，幂等。
    """
    import numpy as np
    ensure_indicator_table(conn)
    c = conn.cursor()

    # 已存在的最新日期（增量场景）
    c.execute('SELECT MAX(date) FROM stock_indicator_daily')
    last_built = c.fetchone()[0]

    # 确定构建范围
    auto_range = start_date is None and end_date is None
    if start_date is None:
        c.execute('SELECT MIN(date) FROM qfq_daily')
        start_date = c.fetchone()[0]
    if end_date is None:
        c.execute('SELECT MAX(date) FROM qfq_daily')
        end_date = c.fetchone()[0]

    # 增量场景下推后起点。force=True 时整段跳过（见 docstring）。
    if not force and last_built and last_built >= start_date:
        c.execute("SELECT MIN(date) FROM qfq_daily WHERE date > ?", (last_built,))
        skip_to = c.fetchone()[0]
        if skip_to:
            start_date = skip_to
        elif auto_range:
            # 表已跟到 qfq_daily 最后一天：不返回的话 start_date 还停在 2005 年，
            # 下面那条 SELECT 会把 1556 万行全捞进内存重算一遍（挂上每日链式
            # 触发后天天踩）。显式传区间的调用是有意重算，照旧放行。
            return {'ok': True, 'built': 0, 'built_symbols': 0, 'n_dates': 0,
                    'msg': f'已是最新（{last_built}）',
                    'dates': (start_date, end_date)}

    # 预热窗口：拉 start_date 之前一段历史，不算入结果，只为了让递推/滚动窗口
    # 在 start_date 当天就已经收敛。
    #
    # 这里原来是 60 自然日（约 40 个交易日），对 max_20 / avg_close_14 / vol_ratio_14
    # 够用，但对 rsi_14 不够：Wilder 是递推，初始均值的权重按 (13/14)^k 衰减，
    # k=40 还残留 5.4%。实测后果是同一天同一只股，全历史 Wilder 与表里存的值差
    # 000002 +0.0009 / 300750 -0.0042 / 000001 -0.196 / 600519 -1.603 ——
    # 也就是说 rsi_14 取决于「全量重建还是增量构建」，同一张表里不可复现。
    # 300 自然日约 200 个交易日，残留降到 3.6e-7，远低于表里 round(.,2) 的精度。
    c.execute("SELECT date(?, '-' || ? || ' days')",
              (start_date, INDICATOR_WARMUP_DAYS))
    warmup_start = c.fetchone()[0]

    # ── 流式按 symbol 处理 ──────────────────────────────────────
    # 原来是 c.fetchall() 把整个区间一次捞进内存、再按 symbol 分组：全量重建
    # （2024-01-02~2026-09-04 再加 300 天预热）约 450 万行，在 CPython 里连
    # 字符串对象约 2.2 GB 峰值。这台机器 31.7 GB 内存实测只剩 0.9 GB 空闲，必炸。
    # 查询本来就按 (symbol, date) 排序、天然分组（走 sqlite_autoindex_qfq_daily_1，
    # 不用额外排序），所以改成边扫边算：峰值内存降到「一只股票的历史 +
    # 500 只的待写批次」，与区间长度无关。
    #
    # 写库必须用另一个 cursor：在迭代 c 的同时调 c.executemany 会打断迭代。
    w = conn.cursor()

    # 进度分母：区间内最后一个交易日有多少只（走 idx_qfq_date，实测 0.1 ms）。
    # 这是个估算：区间中途退市的票不在里面，实际处理数可能略多，所以百分比
    # clamp 到 99，真正的 100 由收尾那次回调给。别为算个准确分母去数
    # COUNT(DISTINCT symbol)—— 1556 万行上实测 45.4 秒。
    c.execute("SELECT COUNT(*) FROM qfq_daily WHERE date = "
              "(SELECT MAX(date) FROM qfq_daily WHERE date <= ?)", (end_date,))
    n_symbols = c.fetchone()[0] or 1

    batch = []
    built_symbols = 0
    result_dates = set()

    def _flush():
        """把攒好的批次写进去。每 500 只一次，避免单事务过大。"""
        if not batch:
            return
        w.executemany('''INSERT OR REPLACE INTO stock_indicator_daily
            (date, symbol, close, open, volume, pct_chg, rsi_14,
             vol_ratio_14, max_5, max_10, max_20, avg_close_5, avg_close_14)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''', batch)
        conn.commit()
        batch.clear()

    def _handle(sym, rows):
        """算一只股票的全部指标，把落在 [start_date, end_date] 内的行攒进 batch。"""
        nonlocal built_symbols
        rows.sort(key=lambda x: x[0])
        dates = [r[0] for r in rows]
        opens = np.array([r[1] for r in rows])
        closes = np.array([r[2] for r in rows])
        volumes = np.array([r[3] for r in rows])

        # 涨跌幅：当日 close vs 前日 close
        prev_close = np.concatenate([[np.nan], closes[:-1]])
        pct_chg = (closes - prev_close) / prev_close * 100

        # RSI 14
        rsi = _calc_rsi_array(closes, 14)

        # 14 日均量（不含当日）
        vol_ratio = np.full(len(closes), np.nan)
        for i in range(14, len(closes)):
            avg_vol = volumes[i - 14:i].mean()
            vol_ratio[i] = volumes[i] / avg_vol if avg_vol > 0 else np.nan

        # N 日最高收盘价（不含当日）：max_5 / max_10 / max_20
        max_5 = np.full(len(closes), np.nan)
        max_10 = np.full(len(closes), np.nan)
        max_20 = np.full(len(closes), np.nan)
        for i in range(5, len(closes)):
            max_5[i] = closes[i - 5:i].max()
        for i in range(10, len(closes)):
            max_10[i] = closes[i - 10:i].max()
        for i in range(20, len(closes)):
            max_20[i] = closes[i - 20:i].max()

        # N 日均价（不含当日）：avg_close_5 / avg_close_14
        avg_close_5 = np.full(len(closes), np.nan)
        avg_close_14 = np.full(len(closes), np.nan)
        for i in range(5, len(closes)):
            avg_close_5[i] = closes[i - 5:i].mean()
        for i in range(14, len(closes)):
            avg_close_14[i] = closes[i - 14:i].mean()

        # 只保留在构建区间内的日期（预热那段只参与计算、不入库）
        for i, d in enumerate(dates):
            if d < start_date or d > end_date:
                continue
            batch.append((d, sym, float(closes[i]), float(opens[i]),
                          float(volumes[i]),
                          round(float(pct_chg[i]), 4) if not np.isnan(pct_chg[i]) else None,
                          round(float(rsi[i]), 2) if not np.isnan(rsi[i]) else None,
                          round(float(vol_ratio[i]), 3) if not np.isnan(vol_ratio[i]) else None,
                          round(float(max_5[i]), 4) if not np.isnan(max_5[i]) else None,
                          round(float(max_10[i]), 4) if not np.isnan(max_10[i]) else None,
                          round(float(max_20[i]), 4) if not np.isnan(max_20[i]) else None,
                          round(float(avg_close_5[i]), 4) if not np.isnan(avg_close_5[i]) else None,
                          round(float(avg_close_14[i]), 4) if not np.isnan(avg_close_14[i]) else None))
            result_dates.add(d)

        built_symbols += 1
        # 每 500 只股票批量写入 + 进度回调
        if built_symbols % 500 == 0:
            _flush()
            if progress_cb:
                pct = min(99, int(built_symbols / n_symbols * 100))
                progress_cb(pct, f'构建指标表 {built_symbols}/{n_symbols} 只股票')

    cur_sym = None
    cur_rows = []
    c.execute('''
        SELECT symbol, date, open, close, volume
        FROM qfq_daily
        WHERE date >= ? AND date <= ?
        ORDER BY symbol ASC, date ASC
    ''', (warmup_start, end_date))
    for sym, d, o, cl, v in c:
        if sym != cur_sym:
            if cur_sym is not None:
                _handle(cur_sym, cur_rows)
            cur_sym, cur_rows = sym, []
        cur_rows.append((d, float(o) if o else 0, float(cl) if cl else 0,
                         float(v) if v else 0))
    if cur_sym is not None:
        _handle(cur_sym, cur_rows)

    # 写入剩余
    _flush()

    if progress_cb:
        progress_cb(100, f'完成：{built_symbols} 只股票 × {len(result_dates)} 天')

    return {'ok': True, 'built_symbols': built_symbols,
            'n_dates': len(result_dates),
            'dates': (start_date, end_date)}


def _check_indicator_table_ready(conn, date):
    """检查指标表是否已建且有该日数据。"""
    c = conn.cursor()
    c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='stock_indicator_daily'")
    if not c.fetchone():
        return False
    c.execute('SELECT COUNT(*) FROM stock_indicator_daily WHERE date=?', (date,))
    return c.fetchone()[0] > 0


# ════════════════════════════════════════════
# 全市场回测引擎
# ════════════════════════════════════════════
def run_picker_strategy(conn, strategy_id, params, start_date, end_date,
                        init_cash=1_000_000.0, buy_ratio=0.2, progress_cb=None):
    """选股策略回测：全市场动态筛选 + 自动买卖。

    与 paper_strategy.run_strategy 的区别：
      - 无固定 universe，每个调仓日动态筛选
      - 复用 paper 账户系统（reset_account / place_order / record_equity）
      - 信号生成是按日的（不是一次性全算），因为候选股每日变化

    Args:
        progress_cb: 可选回调 fn(progress_0_100, message)，用于异步任务进度上报
    """
    def _cb(p, msg):
        if progress_cb:
            try:
                progress_cb(p, msg)
            except Exception:
                pass

    if strategy_id not in STRATEGIES:
        return {'ok': False, 'msg': f'未知策略: {strategy_id}'}
    select_func = _SELECT_FUNCS[strategy_id]
    import core.paper as paper

    # 1. 重置 paper 账户
    _cb(3, '重置模拟账户...')
    paper.reset_account(conn, init_cash)
    # 清空大盘趋势缓存（避免上次回测残留）
    clear_market_trend_cache()

    # 2. 获取所有交易日
    _cb(8, '加载交易日历...')
    all_dates = _trading_days(conn, start_date, end_date)
    if len(all_dates) < 30:
        return {'ok': False, 'msg': '交易日不足 30 天'}
    _cb(10, f'共 {len(all_dates)} 个交易日，开始逐日回测')

    # 2.1 预加载大盘趋势（一次性算完，回测中 O(1) 查询）
    _cb(12, '加载大盘趋势指标...')
    _load_market_trend(conn, end_date)

    # 2.5 预加载持仓相关 K 线 close 反查表（避免每个交易日循环查 SQL）
    # price_cache[symbol][date] = close
    price_cache = {}
    # 预读交易区间内所有出现过的持仓股票的 close（用 paper_positions 当前持仓 + 后续动态追加）
    # 这里先不预加载全市场（太大），按需加载并缓存
    def get_cached_close(sym, date_str):
        """从缓存取 close，未命中则查 SQL 并缓存该 symbol 全部 close。"""
        if sym not in price_cache:
            c0 = conn.cursor()
            c0.execute(
                "SELECT date, close FROM qfq_daily WHERE symbol=? AND date>=? AND date<=?",
                (sym, start_date, end_date),
            )
            price_cache[sym] = {row[0]: float(row[1]) for row in c0.fetchall()}
        return price_cache[sym].get(date_str)

    # 3. 逐日回测
    n_buys = n_sells = 0
    last_rebalance = -999  # 上次调仓日索引
    rebalance_days = int(params.get('rebalance_days', 5)) if strategy_id == 'momentum_top' else 1
    hold_days_limit = int(params.get('hold_days', 5)) if strategy_id == 'oversold_bounce' else 0
    take_profit = float(params.get('take_profit', 10)) if strategy_id == 'oversold_bounce' else 0
    # 涨停板/突破的卖出参数
    exit_n = int(params.get('exit_n', 10)) if strategy_id == 'breakout_select' else 0
    limit_stop_loss = float(params.get('stop_loss_pct', -5)) if strategy_id == 'limit_up_select' else 0
    limit_take_profit = float(params.get('take_profit_pct', 15)) if strategy_id == 'limit_up_select' else 0
    limit_hold_days = int(params.get('hold_days', 3)) if strategy_id == 'limit_up_select' else 0

    # 记录每只股票的买入价和买入日期（用于卖出判断）
    # 从 paper_positions 表读，但需要 buy_price/buy_date，这里用一个内存 map 补充
    buy_info = {}  # {symbol: {'price': float, 'date': str, 'idx': int}}

    n_dates = len(all_dates)
    _last_cb_i = -1  # 上次回调的交易日索引，避免重复回调

    for i, today in enumerate(all_dates):
        # ── 进度上报（每个交易日一次，按 i/n_dates 比例映射到 10~90）──
        # 同一日内多次回调会写共享 dict，用 _last_cb_i 节流
        if i > _last_cb_i:
            _last_cb_i = i
            pct = 10 + int(i / max(n_dates - 1, 1) * 80)
            _cb(pct, f'回测中 {i+1}/{n_dates}（{today}）')

        # ── 卖出判断（在买入前）──
        c = conn.cursor()
        c.execute("SELECT symbol, qty FROM paper_positions WHERE qty > 0")
        positions = c.fetchall()

        for sym, qty in positions:
            if sym not in buy_info:
                continue
            info = buy_info[sym]
            days_held = i - info['idx']
            # 取当日 close（用缓存，避免每个交易日循环查 SQL）
            cur_close = get_cached_close(sym, today)
            if not cur_close:
                continue
            cum_pct = (cur_close - info['price']) / info['price'] * 100

            should_sell = False
            sell_reason = ''

            if strategy_id == 'oversold_bounce':
                if cum_pct >= take_profit:
                    should_sell, sell_reason = True, f'止盈{cum_pct:+.1f}%'
                elif days_held >= hold_days_limit:
                    should_sell, sell_reason = True, f'持{days_held}天到期'

            elif strategy_id == 'breakout_select':
                # 跌破 exit_n 日新低
                c3 = conn.cursor()
                c3.execute(
                    "SELECT MIN(close) FROM qfq_daily WHERE symbol=? AND date < ? "
                    "AND date >= (SELECT date FROM qfq_daily WHERE symbol=? AND date < ? ORDER BY date DESC LIMIT 1 OFFSET ?)",
                    (sym, today, sym, today, exit_n - 1),
                )
                row3 = c3.fetchone()
                if row3 and row3[0] and cur_close < float(row3[0]):
                    should_sell, sell_reason = True, f'跌破{exit_n}日新低'

            elif strategy_id == 'limit_up_select':
                if cum_pct <= limit_stop_loss:
                    should_sell, sell_reason = True, f'止损{cum_pct:+.1f}%'
                elif cum_pct >= limit_take_profit:
                    should_sell, sell_reason = True, f'止盈{cum_pct:+.1f}%'
                elif days_held >= limit_hold_days:
                    should_sell, sell_reason = True, f'持{days_held}天到期'
                elif days_held >= 1:
                    # 次日不涨停卖出：检查当日涨幅
                    c3 = conn.cursor()
                    c3.execute(
                        "SELECT close, LAG(close) OVER (ORDER BY date) FROM qfq_daily "
                        "WHERE symbol=? AND date<=? ORDER BY date DESC LIMIT 2",
                        (sym, today),
                    )
                    rows3 = c3.fetchall()
                    if len(rows3) >= 2:
                        # rows3 是 DESC 顺序：第一条是今日，第二条是昨日
                        today_close = float(rows3[0][0])
                        prev_close = float(rows3[1][1]) if rows3[1][1] else float(rows3[1][0])
                        if prev_close > 0:
                            today_pct = (today_close - prev_close) / prev_close * 100
                            limit_pct = float(params.get('limit_pct', 9.5))
                            if today_pct < limit_pct:
                                should_sell, sell_reason = True, f'未涨停{today_pct:.1f}%'

            elif strategy_id == 'momentum_top':
                # 动量策略：调仓日卖出不在新候选名单的股票
                pass  # 在买入阶段处理

            if should_sell:
                res = paper.place_order(conn, sym, '', 'sell', cur_close, qty, today)
                if res.get('ok'):
                    n_sells += 1
                    buy_info.pop(sym, None)

        # ── 买入判断 ──
        should_select = False
        if strategy_id == 'momentum_top':
            if i - last_rebalance >= rebalance_days:
                should_select = True
                last_rebalance = i
        else:
            should_select = True

        # 大盘择时过滤：trend='down' 时跳过买入（仅清仓不入场，避开熊市）
        if should_select:
            trend = _market_trend_at(conn, today)
            if trend == 'down':
                should_select = False
                # 大盘下行时，强制清掉所有持仓避险
                c = conn.cursor()
                c.execute("SELECT symbol, qty FROM paper_positions WHERE qty > 0")
                for sym, qty in c.fetchall():
                    px = get_cached_close(sym, today)
                    if px:
                        res = paper.place_order(conn, sym, '', 'sell', px, qty, today)
                        if res.get('ok'):
                            n_sells += 1
                            buy_info.pop(sym, None)

        if should_select:
            candidates = select_func(conn, today, params)
            # 过滤掉已持仓的
            c = conn.cursor()
            c.execute("SELECT symbol FROM paper_positions WHERE qty > 0")
            held = set(r[0] for r in c.fetchall())
            candidates = [x for x in candidates if x['symbol'] not in held]

            # 动量策略：调仓日卖出不在新候选名单的
            if strategy_id == 'momentum_top':
                new_set = set(x['symbol'] for x in candidates)
                c = conn.cursor()
                c.execute("SELECT symbol, qty FROM paper_positions WHERE qty > 0")
                for sym, qty in c.fetchall():
                    if sym not in new_set:
                        px = get_cached_close(sym, today)
                        if px:
                            res = paper.place_order(conn, sym, '', 'sell', px, qty, today)
                            if res.get('ok'):
                                n_sells += 1
                                buy_info.pop(sym, None)

            # 买入候选
            for cand in candidates:
                acc = paper.get_account(conn)
                if acc['cash'] < init_cash * 0.05:  # 现金不足 5% 停止
                    break
                amount = acc['cash'] * buy_ratio
                price = cand['close']
                qty = int(amount / price / 100) * 100
                if qty >= 100:
                    # 涨停板策略：次日开盘价买入
                    if strategy_id == 'limit_up_select' and i + 1 < len(all_dates):
                        next_date = all_dates[i + 1]
                        c2 = conn.cursor()
                        c2.execute("SELECT open FROM qfq_daily WHERE symbol=? AND date=?",
                                   (cand['symbol'], next_date))
                        row = c2.fetchone()
                        if row and row[0]:
                            price = float(row[0])
                            qty = int(amount / price / 100) * 100
                            if qty < 100:
                                continue
                            today_buy = next_date
                        else:
                            continue  # 无次日数据，跳过
                    else:
                        today_buy = today

                    res = paper.place_order(conn, cand['symbol'], cand.get('name', ''),
                                            'buy', price, qty, today_buy)
                    if res.get('ok'):
                        n_buys += 1
                        buy_info[cand['symbol']] = {
                            'price': price, 'date': today_buy,
                            'idx': all_dates.index(today_buy) if today_buy in all_dates else i,
                        }

        # ── 记录净值 ──
        # 用当日 close 估值持仓（用缓存）
        held_syms = list(buy_info.keys())
        price_map = {}
        for sym in held_syms:
            px = get_cached_close(sym, today)
            if px:
                price_map[sym] = px

        def price_lookup(s, _pm=price_map):
            return _pm.get(s)
        paper.record_equity(conn, today, price_lookup=price_lookup)

    # 4. 统计
    _cb(93, '统计收益与夏普...')
    summary = paper.get_summary(conn, price_lookup=lambda s: None, equity_days=9999, trade_limit=9999)
    acc = summary['account']
    stats = summary['stats']

    # 夏普比率
    equity = summary['equity']
    sharpe = 0.0
    if len(equity) >= 2:
        rets = []
        for j in range(1, len(equity)):
            prev = equity[j - 1]['total_value']
            cur = equity[j]['total_value']
            if prev > 0:
                rets.append((cur - prev) / prev)
        if rets:
            mean_r = sum(rets) / len(rets)
            var_r = sum((r - mean_r) ** 2 for r in rets) / max(len(rets) - 1, 1)
            std_r = math.sqrt(var_r)
            sharpe = (mean_r / std_r * math.sqrt(252)) if std_r > 0 else 0.0

    return {
        'ok': True,
        'strategy_id': strategy_id,
        'strategy_name': STRATEGIES[strategy_id]['name'],
        'params': params,
        'universe': '全A股',
        'start_date': start_date,
        'end_date': end_date,
        'init_cash': init_cash,
        'summary': summary,
        'n_buys': n_buys,
        'n_sells': n_sells,
        'sharpe': round(sharpe, 3),
    }


# ════════════════════════════════════════════
# 持久化（复用 paper_strategy_runs 表，加 strategy_type 区分）
# ════════════════════════════════════════════
def ensure_picker_table(conn):
    """选股策略结果持久化表（独立于 paper_strategy_runs）。"""
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS picker_strategy_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            strategy_id TEXT NOT NULL,
            strategy_name TEXT,
            params_json TEXT,
            start_date TEXT,
            end_date TEXT,
            init_cash REAL,
            final_value REAL,
            return_pct REAL,
            max_drawdown REAL,
            sharpe REAL,
            win_rate REAL,
            n_trades INTEGER,
            n_buys INTEGER,
            n_sells INTEGER,
            equity_json TEXT,
            trades_json TEXT,
            positions_json TEXT
        )
    ''')
    conn.commit()


def save_picker_run(conn, run_result):
    """保存选股策略回测结果。"""
    summary = run_result['summary']
    acc = summary['account']
    stats = summary['stats']
    c = conn.cursor()
    c.execute('''
        INSERT INTO picker_strategy_runs
        (strategy_id, strategy_name, params_json, start_date, end_date,
         init_cash, final_value, return_pct, max_drawdown, sharpe, win_rate,
         n_trades, n_buys, n_sells, equity_json, trades_json, positions_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', (
        run_result['strategy_id'],
        run_result['strategy_name'],
        json.dumps(run_result['params'], ensure_ascii=False),
        run_result['start_date'],
        run_result['end_date'],
        run_result['init_cash'],
        acc['total_value'],
        acc['return_pct'],
        stats['max_drawdown'],
        run_result['sharpe'],
        stats['win_rate'],
        stats['n_trades'],
        run_result['n_buys'],
        run_result['n_sells'],
        json.dumps(summary['equity'], ensure_ascii=False),
        json.dumps(summary.get('trades', []), ensure_ascii=False),
        json.dumps(summary.get('positions', []), ensure_ascii=False),
    ))
    run_id = c.lastrowid
    conn.commit()
    return run_id


def list_picker_runs(conn, limit=20):
    c = conn.cursor()
    c.execute('''
        SELECT id, run_at, strategy_id, strategy_name, params_json,
               start_date, end_date, init_cash, final_value, return_pct,
               max_drawdown, sharpe, win_rate, n_trades, n_buys, n_sells
        FROM picker_strategy_runs ORDER BY id DESC LIMIT ?
    ''', (limit,))
    rows = []
    for r in c.fetchall():
        rows.append({
            'id': r[0], 'run_at': r[1], 'strategy_id': r[2], 'strategy_name': r[3],
            'params': json.loads(r[4]) if r[4] else {},
            'start_date': r[5], 'end_date': r[6],
            'init_cash': r[7], 'final_value': round(r[8] or 0, 2),
            'return_pct': round(r[9] or 0, 3),
            'max_drawdown': round(r[10] or 0, 3),
            'sharpe': round(r[11] or 0, 3),
            'win_rate': round(r[12] or 0, 4),
            'n_trades': r[13], 'n_buys': r[14], 'n_sells': r[15],
        })
    return rows


def get_picker_run_detail(conn, run_id):
    """取某次选股回测的明细。"""
    c = conn.cursor()
    c.execute(
        "SELECT equity_json, trades_json, positions_json, strategy_name, params_json "
        "FROM picker_strategy_runs WHERE id=?",
        (run_id,),
    )
    r = c.fetchone()
    if not r:
        return None
    return {
        'run_id': run_id,
        'strategy_name': r[3],
        'params': json.loads(r[4]) if r[4] else {},
        'equity': json.loads(r[0]) if r[0] else [],
        'trades': json.loads(r[1]) if r[1] else [],
        'positions': json.loads(r[2]) if r[2] else [],
    }


def compare_picker_runs(conn, ids):
    """对比多次选股回测结果。"""
    results = []
    c = conn.cursor()
    for rid in ids:
        c.execute('''
            SELECT id, strategy_id, strategy_name, params_json, start_date, end_date,
                   init_cash, final_value, return_pct, max_drawdown, sharpe,
                   win_rate, n_trades, n_buys, n_sells, equity_json
            FROM picker_strategy_runs WHERE id=?
        ''', (rid,))
        r = c.fetchone()
        if not r:
            continue
        equity = json.loads(r[15]) if r[15] else []
        results.append({
            "run_id": r[0], "strategy_id": r[1], "strategy_name": r[2],
            "params": json.loads(r[3]) if r[3] else {},
            "start_date": r[4], "end_date": r[5],
            "init_cash": r[6],
            "final_value": round(r[7] or 0, 2),
            "return_pct": round(r[8] or 0, 3),
            "max_drawdown": round(r[9] or 0, 3),
            "sharpe": round(r[10] or 0, 3),
            "win_rate": round(r[11] or 0, 4),
            "n_trades": r[12], "n_buys": r[13], "n_sells": r[14],
            "equity": equity,
        })
    return results
