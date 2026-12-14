#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""简单策略库 + 回测引擎：把策略跑到模拟实盘 paper 账户。

设计原则：
  - 策略与回测引擎解耦：每个策略只需实现 generate_signals(klines) -> [{date, signal, ...}]
  - 回测引擎统一处理：资金管理、下单、费用、净值快照、统计
  - 策略对比：每次回测结果可保存到 paper_strategy_runs 表供横向对比

内置 2 个简单策略：
  1. double_ma_rsi  双均线 + RSI 过滤（MA10 上穿 MA30 且 RSI<70 买入，死叉卖出）
  2. boll_breakout  布林带突破（收盘价跌破下轨买入，回到中轨或突破上轨卖出）
"""
from __future__ import annotations
import json
import math
import os
import sqlite3
from datetime import datetime

DEFAULT_UNIVERSE = [
    ('600519', '贵州茅台'),
    ('000001', '平安银行'),
    ('601318', '中国平安'),
    ('300750', '宁德时代'),
    ('000858', '五粮液'),
]


# ════════════════════════════════════════════
# 指标计算
# ════════════════════════════════════════════
def calc_ma(closes, n):
    out = [None] * len(closes)
    for i in range(n - 1, len(closes)):
        out[i] = sum(closes[i - n + 1: i + 1]) / n
    return out


def calc_rsi(closes, n=14):
    out = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains, losses = [], []
    for i in range(1, n + 1):
        ch = closes[i] - closes[i - 1]
        gains.append(max(ch, 0))
        losses.append(max(-ch, 0))
    avg_gain = sum(gains) / n
    avg_loss = sum(losses) / n
    out[n] = 100 - 100 / (1 + (avg_gain / avg_loss if avg_loss > 0 else float('inf'))) if avg_loss > 0 else 100.0
    for i in range(n + 1, len(closes)):
        ch = closes[i] - closes[i - 1]
        avg_gain = (avg_gain * (n - 1) + max(ch, 0)) / n
        avg_loss = (avg_loss * (n - 1) + max(-ch, 0)) / n
        out[i] = 100 - 100 / (1 + (avg_gain / avg_loss if avg_loss > 0 else float('inf'))) if avg_loss > 0 else 100.0
    return out


def calc_boll(closes, n=20, k=2):
    """布林带：中轨=MA(n)，上下轨=中轨 ± k*std(n)。"""
    mid = [None] * len(closes)
    upper = [None] * len(closes)
    lower = [None] * len(closes)
    for i in range(n - 1, len(closes)):
        window = closes[i - n + 1: i + 1]
        m = sum(window) / n
        var = sum((x - m) ** 2 for x in window) / n
        std = math.sqrt(var)
        mid[i] = m
        upper[i] = m + k * std
        lower[i] = m - k * std
    return mid, upper, lower


def calc_ema(closes, n):
    """指数移动平均。"""
    out = [None] * len(closes)
    if len(closes) < n:
        return out
    k = 2 / (n + 1)
    # 第一个 EMA = 前 n 个的 SMA
    out[n - 1] = sum(closes[:n]) / n
    for i in range(n, len(closes)):
        out[i] = closes[i] * k + out[i - 1] * (1 - k)
    return out


def calc_macd(closes, fast=12, slow=26, signal=9):
    """MACD：DIF=EMA(fast)-EMA(slow)，DEA=EMA(signal, DIF)，柱=DIF-DEA。"""
    ema_f = calc_ema(closes, fast)
    ema_s = calc_ema(closes, slow)
    dif = [None] * len(closes)
    for i in range(len(closes)):
        if ema_f[i] is not None and ema_s[i] is not None:
            dif[i] = ema_f[i] - ema_s[i]
    # DEA = EMA(signal, DIF)，仅在 DIF 有值的段计算
    valid_start = next((i for i, v in enumerate(dif) if v is not None), len(dif))
    dea = [None] * len(closes)
    if valid_start < len(dif):
        seg = dif[valid_start:]
        if len(seg) >= signal:
            k = 2 / (signal + 1)
            dea[valid_start + signal - 1] = sum(seg[:signal]) / signal
            for i in range(valid_start + signal, len(dif)):
                dea[i] = dif[i] * k + dea[i - 1] * (1 - k)
    hist = [None] * len(closes)
    for i in range(len(closes)):
        if dif[i] is not None and dea[i] is not None:
            hist[i] = dif[i] - dea[i]
    return dif, dea, hist


# ════════════════════════════════════════════
# 策略定义
# ════════════════════════════════════════════
STRATEGIES = {
    'double_ma_rsi': {
        'name': '双均线 + RSI 过滤',
        'desc': 'MA10 上穿 MA30 且 RSI(14) < 70 时买入（避免追高）；MA10 下穿 MA30 时卖出',
        'params': {
            'ma_fast': {'default': 10, 'min': 2, 'max': 60, 'desc': '快线周期'},
            'ma_slow': {'default': 30, 'min': 5, 'max': 200, 'desc': '慢线周期'},
            'rsi_max': {'default': 70, 'min': 50, 'max': 100, 'desc': '买入时 RSI 上限'},
        },
    },
    'boll_breakout': {
        'name': '布林带突破',
        'desc': '收盘价跌破下轨时买入（超卖反弹）；回到中轨之上或突破上轨时卖出',
        'params': {
            'boll_n': {'default': 20, 'min': 5, 'max': 60, 'desc': '布林带周期'},
            'boll_k': {'default': 2.0, 'min': 1.0, 'max': 3.0, 'desc': '布林带宽度倍数'},
        },
    },
    'macd_cross': {
        'name': 'MACD 金叉死叉',
        'desc': 'DIF 上穿 DEA（金叉）买入；DIF 下穿 DEA（死叉）卖出。趋势追踪经典策略',
        'params': {
            'fast': {'default': 12, 'min': 5, 'max': 30, 'desc': '快线 EMA 周期'},
            'slow': {'default': 26, 'min': 10, 'max': 60, 'desc': '慢线 EMA 周期'},
            'signal': {'default': 9, 'min': 3, 'max': 20, 'desc': '信号线 EMA 周期'},
        },
    },
    'rsi_oversold': {
        'name': 'RSI 超卖反弹',
        'desc': 'RSI(14) 跌破 30 后回升至 30 之上买入（超卖反转）；RSI 升至 70 之上卖出。均值回归策略',
        'params': {
            'rsi_period': {'default': 14, 'min': 5, 'max': 30, 'desc': 'RSI 周期'},
            'rsi_buy': {'default': 30, 'min': 15, 'max': 45, 'desc': '买入触发线（上穿此值）'},
            'rsi_sell': {'default': 70, 'min': 55, 'max': 90, 'desc': '卖出触发线'},
        },
    },
    'momentum_breakout': {
        'name': '动量突破',
        'desc': '收盘价创 N 日新高买入（突破上涨）；收盘价跌破 N 日新低卖出（突破下跌）。海龟法则简化版',
        'params': {
            'break_n': {'default': 20, 'min': 5, 'max': 60, 'desc': '突破周期（N 日最高/最低）'},
            'exit_n': {'default': 10, 'min': 3, 'max': 30, 'desc': '退出周期（跌破 N 日最低卖出）'},
        },
    },
    'grid_dca': {
        'name': '网格定投',
        'desc': '每隔 N 个交易日固定买入一次（等额），不卖出。适合长期定投场景，验证成本平均效应',
        'params': {
            'buy_interval': {'default': 5, 'min': 1, 'max': 20, 'desc': '买入间隔（交易日）'},
            'buy_amount': {'default': 50000, 'min': 5000, 'max': 200000, 'desc': '每次买入金额'},
        },
    },
    'limit_up_chase': {
        'name': '抓涨停板',
        'desc': '今日涨停（涨幅≥9.5%）次日开盘价买入，赌连板。卖出信号次日开盘价执行，带止损止盈和最大持有天数控制（贴近实盘 T+1）',
        'params': {
            'limit_pct': {'default': 9.5, 'min': 4.5, 'max': 19.5, 'desc': '涨停阈值（主板9.5/创业板19.5/ST4.5）'},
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
# 信号生成（每个策略独立函数）
# ════════════════════════════════════════════
def _signals_double_ma_rsi(bars, params):
    """bars: [{date, close, ...}, ...] 升序。返回 [{date, action, price, reason}]。"""
    closes = [b['close'] for b in bars]
    dates = [b['date'] for b in bars]
    ma_f = calc_ma(closes, int(params.get('ma_fast', 10)))
    ma_s = calc_ma(closes, int(params.get('ma_slow', 30)))
    rsi = calc_rsi(closes, 14)
    rsi_max = float(params.get('rsi_max', 70))

    signals = []
    for i in range(1, len(closes)):
        if ma_f[i] is None or ma_s[i] is None or rsi[i] is None:
            continue
        if ma_f[i - 1] is None or ma_s[i - 1] is None:
            continue
        # 金叉
        if ma_f[i - 1] <= ma_s[i - 1] and ma_f[i] > ma_s[i] and rsi[i] < rsi_max:
            signals.append({'date': dates[i], 'action': 'buy', 'price': closes[i],
                            'reason': f'MA{int(params.get("ma_fast",10))}上穿MA{int(params.get("ma_slow",30))} RSI={rsi[i]:.1f}'})
        # 死叉
        elif ma_f[i - 1] >= ma_s[i - 1] and ma_f[i] < ma_s[i]:
            signals.append({'date': dates[i], 'action': 'sell', 'price': closes[i],
                            'reason': f'MA{int(params.get("ma_fast",10))}下穿MA{int(params.get("ma_slow",30))}'})
    return signals


def _signals_boll_breakout(bars, params):
    """跌破下轨买入；回到中轨之上或突破上轨卖出。"""
    closes = [b['close'] for b in bars]
    dates = [b['date'] for b in bars]
    n = int(params.get('boll_n', 20))
    k = float(params.get('boll_k', 2.0))
    mid, upper, lower = calc_boll(closes, n, k)

    signals = []
    for i in range(1, len(closes)):
        if mid[i] is None or lower[i] is None or upper[i] is None:
            continue
        prev_mid_ok = i > 0 and mid[i - 1] is not None
        prev_lower_ok = i > 0 and lower[i - 1] is not None
        # 买入：收盘价低于下轨（超卖反弹信号）
        if closes[i] < lower[i]:
            signals.append({'date': dates[i], 'action': 'buy', 'price': closes[i],
                            'reason': f'跌破下轨{lower[i]:.2f}'})
        # 卖出：从下方回到中轨之上
        elif prev_mid_ok and closes[i] > mid[i] and closes[i - 1] <= mid[i - 1]:
            signals.append({'date': dates[i], 'action': 'sell', 'price': closes[i],
                            'reason': f'回到中轨{mid[i]:.2f}之上'})
        # 卖出：突破上轨
        elif closes[i] > upper[i]:
            signals.append({'date': dates[i], 'action': 'sell', 'price': closes[i],
                            'reason': f'突破上轨{upper[i]:.2f}'})
    return signals


def _signals_macd_cross(bars, params):
    """MACD 金叉买入、死叉卖出。"""
    closes = [b['close'] for b in bars]
    dates = [b['date'] for b in bars]
    fast = int(params.get('fast', 12))
    slow = int(params.get('slow', 26))
    signal = int(params.get('signal', 9))
    dif, dea, hist = calc_macd(closes, fast, slow, signal)

    signals = []
    for i in range(1, len(closes)):
        if dif[i] is None or dea[i] is None or dif[i - 1] is None or dea[i - 1] is None:
            continue
        # 金叉：昨日 DIF<=DEA，今日 DIF>DEA
        if dif[i - 1] <= dea[i - 1] and dif[i] > dea[i]:
            signals.append({'date': dates[i], 'action': 'buy', 'price': closes[i],
                            'reason': f'MACD金叉 DIF={dif[i]:.3f}>DEA={dea[i]:.3f}'})
        # 死叉：昨日 DIF>=DEA，今日 DIF<DEA
        elif dif[i - 1] >= dea[i - 1] and dif[i] < dea[i]:
            signals.append({'date': dates[i], 'action': 'sell', 'price': closes[i],
                            'reason': f'MACD死叉 DIF={dif[i]:.3f}<DEA={dea[i]:.3f}'})
    return signals


def _signals_rsi_oversold(bars, params):
    """RSI 跌破 buy 线后回升至其上买入；升至 sell 线之上卖出。"""
    closes = [b['close'] for b in bars]
    dates = [b['date'] for b in bars]
    period = int(params.get('rsi_period', 14))
    rsi_buy = float(params.get('rsi_buy', 30))
    rsi_sell = float(params.get('rsi_sell', 70))
    rsi = calc_rsi(closes, period)

    signals = []
    oversold_flag = False  # 是否曾跌破 buy 线（等待回升触发）
    for i in range(1, len(closes)):
        if rsi[i] is None or rsi[i - 1] is None:
            continue
        # 标记曾进入超卖区
        if rsi[i] < rsi_buy:
            oversold_flag = True
        # 买入触发：从超卖区回升，上穿 buy 线
        if oversold_flag and rsi[i - 1] <= rsi_buy < rsi[i]:
            signals.append({'date': dates[i], 'action': 'buy', 'price': closes[i],
                            'reason': f'RSI回升{rsi[i]:.1f}上穿{rsi_buy}'})
            oversold_flag = False
        # 卖出触发：上穿 sell 线
        elif rsi[i - 1] < rsi_sell <= rsi[i]:
            signals.append({'date': dates[i], 'action': 'sell', 'price': closes[i],
                            'reason': f'RSI升至{rsi[i]:.1f}超买'})
    return signals


def _signals_momentum_breakout(bars, params):
    """创 N 日新高买入；跌破 exit_n 日新低卖出。"""
    closes = [b['close'] for b in bars]
    dates = [b['date'] for b in bars]
    break_n = int(params.get('break_n', 20))
    exit_n = int(params.get('exit_n', 10))

    signals = []
    for i in range(1, len(closes)):
        if i < break_n or i < exit_n:
            continue
        # N 日最高（不含当日，避免每次都触发）
        prev_high = max(closes[i - break_n: i])
        prev_low_exit = min(closes[i - exit_n: i])
        # 买入：突破 N 日最高
        if closes[i] > prev_high:
            signals.append({'date': dates[i], 'action': 'buy', 'price': closes[i],
                            'reason': f'突破{break_n}日新高{prev_high:.2f}'})
        # 卖出：跌破 exit_n 日最低
        elif closes[i] < prev_low_exit:
            signals.append({'date': dates[i], 'action': 'sell', 'price': closes[i],
                            'reason': f'跌破{exit_n}日新低{prev_low_exit:.2f}'})
    return signals


def _signals_grid_dca(bars, params):
    """每隔 N 个交易日等额买入，不卖出（定投策略）。"""
    closes = [b['close'] for b in bars]
    dates = [b['date'] for b in bars]
    interval = int(params.get('buy_interval', 5))
    # buy_amount 不在信号里体现，实际金额由回测引擎的 buy_ratio 控制
    # 这里只产生买入信号，回测引擎按 buy_ratio 算数量
    signals = []
    # 从第 interval 个交易日开始，每 interval 天买入
    for i in range(interval, len(closes), interval):
        signals.append({'date': dates[i], 'action': 'buy', 'price': closes[i],
                        'reason': f'定投第{(i // interval) + 1}期'})
    return signals


def _signals_limit_up_chase(bars, params):
    """抓涨停板策略（贴近实盘）：涨停日次日开盘价买入，卖出信号次日开盘价执行。

    现实交易逻辑（消除前视偏差）：
      买入：当日 pct_chg >= limit_pct（涨停）→ 次日开盘价买入
      卖出（信号触发后次日开盘价成交）：
        1. 止损：累计收益 <= stop_loss_pct
        2. 止盈：累计收益 >= take_profit_pct
        3. 未涨停：当日 pct_chg < limit_pct（动能减弱）
        4. 到期：持有天数 >= hold_days
    """
    limit_pct = float(params.get('limit_pct', 9.5))
    hold_days = int(params.get('hold_days', 3))
    stop_loss = float(params.get('stop_loss_pct', -5))
    take_profit = float(params.get('take_profit_pct', 15))

    signals = []
    holding = False
    buy_price = 0.0
    buy_idx = -1
    pending_buy = False         # 待买入（涨停日次日开盘成交）
    pending_sell_reason = None  # 待卖出（信号次日开盘成交）

    for i in range(len(bars)):
        bar = bars[i]
        pct = bar.get('pct_chg', 0) or 0
        close = bar['close']
        open_price = bar.get('open') or close
        date = bar['date']

        # 优先处理待执行的卖出订单（次日开盘价成交）
        if pending_sell_reason and holding:
            signals.append({'date': date, 'action': 'sell', 'price': open_price,
                            'reason': pending_sell_reason})
            holding = False
            buy_price = 0.0
            buy_idx = -1
            pending_sell_reason = None
            # 卖出当日若涨停，可准备次日买入
            if pct >= limit_pct:
                pending_buy = True
            continue

        # 处理待执行的买入订单（次日开盘价成交）
        if pending_buy and not holding:
            prev_pct = bars[i - 1].get('pct_chg', 0) or 0 if i > 0 else 0
            signals.append({'date': date, 'action': 'buy', 'price': open_price,
                            'reason': f'昨涨停{prev_pct:.2f}%今开盘买'})
            holding = True
            buy_price = open_price
            buy_idx = i
            pending_buy = False
            continue  # 买入当日不判断卖出（T+1）

        if not holding:
            # 买入信号：今日涨停 → 次日开盘买入
            if pct >= limit_pct:
                pending_buy = True
        else:
            # 持有中，判断卖出信号（T+1：买入次日才开始判断）
            days_held = i - buy_idx
            cum_pct = (close - buy_price) / buy_price * 100 if buy_price > 0 else 0

            sell_reason = None
            if cum_pct <= stop_loss:
                sell_reason = f'止损{cum_pct:+.2f}%'
            elif cum_pct >= take_profit:
                sell_reason = f'止盈{cum_pct:+.2f}%'
            elif pct < limit_pct:
                sell_reason = f'未涨停{pct:.2f}%'
            elif days_held >= hold_days:
                sell_reason = f'持{days_held}天到期'

            if sell_reason:
                pending_sell_reason = sell_reason

    return signals


_SIGNAL_FUNCS = {
    'double_ma_rsi': _signals_double_ma_rsi,
    'boll_breakout': _signals_boll_breakout,
    'macd_cross': _signals_macd_cross,
    'rsi_oversold': _signals_rsi_oversold,
    'momentum_breakout': _signals_momentum_breakout,
    'grid_dca': _signals_grid_dca,
    'limit_up_chase': _signals_limit_up_chase,
}


# ════════════════════════════════════════════
# 回测引擎
# ════════════════════════════════════════════
def load_klines(conn, symbol, start_date, end_date):
    """返回 list of dict：[{date, close, open, high, low, pct_chg, volume}, ...] 升序。

    pct_chg 字段为 None 时用前日收盘价自行计算涨幅。
    """
    c = conn.cursor()
    c.execute(
        "SELECT date, close, open, high, low, pct_chg, volume "
        "FROM qfq_daily WHERE symbol=? AND date>=? AND date<=? ORDER BY date ASC",
        (symbol, start_date, end_date),
    )
    result = []
    prev_close = None
    for r in c.fetchall():
        close = float(r[1])
        # pct_chg 为空时用前日收盘价计算
        if r[5] is not None:
            pct = float(r[5])
        elif prev_close and prev_close > 0:
            pct = (close - prev_close) / prev_close * 100
        else:
            pct = 0.0
        result.append({
            'date': r[0], 'close': close,
            'open': float(r[2] or r[1]),
            'high': float(r[3] or r[1]),
            'low': float(r[4] or r[1]),
            'pct_chg': pct,
            'volume': float(r[6] or 0),
        })
        prev_close = close
    return result


def run_strategy(conn, strategy_id, params, universe, start_date, end_date,
                 init_cash=1_000_000.0, buy_ratio=0.25, klines_cache=None,
                 stop_loss_pct=None, max_dd_circuit=None, cooldown_days=5):
    """把策略跑到 paper 账户，返回统计结果。

    会重置 paper 账户（清空持仓和交易），跑完后 paper_trades 就是本次策略的全部交易。

    Args:
        strategy_id: STRATEGIES 的 key
        params: 策略参数 dict
        universe: [(symbol, name), ...]
        start_date/end_date: 回测区间
        init_cash: 初始资金
        buy_ratio: 每次建仓用可用现金的比例
        klines_cache: 可选，预加载的 K 线缓存 {symbol: bars}，避免重复 SQL 查询
        stop_loss_pct: 个股止损线（%），如 -8.0 表示浮亏 8% 强制卖出；None/0 不启用
        max_dd_circuit: 账户级回撤熔断阈值（%），如 15.0 表示从历史最高净值回撤 15% 触发清仓；None/0 不启用
        cooldown_days: 熔断后冷却交易日数，期间禁止买入

    Returns:
        {ok, summary, strategy_id, params, ...}
    """
    if strategy_id not in STRATEGIES:
        return {'ok': False, 'msg': f'未知策略: {strategy_id}'}
    sig_func = _SIGNAL_FUNCS[strategy_id]
    # 延迟 import 避免循环依赖
    import core.paper as paper

    # 1. 重置 paper 账户
    paper.reset_account(conn, init_cash)

    # 2. 拉取所有标的 K 线 + 生成信号
    all_signals = []  # [(date, symbol, name, action, price, reason)]
    klines_map = {}
    for sym, name in universe:
        # 优先用缓存，避免每次回测都查 DB
        if klines_cache is not None and sym in klines_cache:
            bars = klines_cache[sym]
        else:
            bars = load_klines(conn, sym, start_date, end_date)
            if klines_cache is not None:
                klines_cache[sym] = bars
        if len(bars) < 30:
            continue
        klines_map[sym] = bars
        sigs = sig_func(bars, params)
        for s in sigs:
            all_signals.append((s['date'], sym, name, s['action'], s['price'], s['reason']))

    # 按日期升序处理
    all_signals.sort(key=lambda x: (x[0], x[1]))

    # 3. 收集所有交易日 + 构建 date->close 反查表（避免线性扫描）
    all_dates = sorted(set(b['date'] for bars in klines_map.values() for b in bars))
    # price_index[symbol][date] = close
    price_index = {}
    for sym, bars in klines_map.items():
        price_index[sym] = {b['date']: b['close'] for b in bars}

    # 4. 遍历信号下单
    n_buys = n_sells = 0
    n_stop_loss = n_circuit = 0  # 风控触发次数
    sig_idx = 0
    # 内存中持仓缓存（避免每次信号都查 paper_positions 表）
    held_qty = {}  # {symbol: qty}
    c = conn.cursor()
    c.execute("SELECT symbol, qty FROM paper_positions")
    for r in c.fetchall():
        if r[1] and r[1] > 0:
            held_qty[r[0]] = r[1]

    # 风控参数归一化（None/0 不启用）
    sl_enabled = stop_loss_pct is not None and float(stop_loss_pct) < 0
    sl_threshold = float(stop_loss_pct) if sl_enabled else 0.0
    circuit_enabled = max_dd_circuit is not None and float(max_dd_circuit) > 0
    circuit_threshold_pct = float(max_dd_circuit) if circuit_enabled else 0.0
    cooldown_n = max(1, int(cooldown_days)) if cooldown_days else 5

    # 账户级回撤熔断状态
    peak_value = init_cash
    cooldown_until_idx = -1  # 在此索引之前禁止买入

    for today_idx, today in enumerate(all_dates):
        # ── 4a. 个股止损检查（在信号处理前）──
        if sl_enabled:
            for sym in list(held_qty.keys()):
                qty = held_qty.get(sym, 0)
                if qty <= 0:
                    continue
                px = price_index.get(sym, {}).get(today)
                if not px or px <= 0:
                    continue
                c.execute("SELECT name, avg_cost FROM paper_positions WHERE symbol=?", (sym,))
                row = c.fetchone()
                if not row:
                    continue
                pos_name, cost = row[0] or '', float(row[1] or 0)
                if cost <= 0:
                    continue
                loss_pct = (px - cost) / cost * 100
                if loss_pct <= sl_threshold:
                    res = paper.place_order(conn, sym, pos_name, 'sell', px, qty, today)
                    if res.get('ok'):
                        n_sells += 1
                        n_stop_loss += 1
                        held_qty[sym] = 0

        # ── 4b. 处理当日所有信号（冷却期禁止买入）──
        in_cooldown = today_idx < cooldown_until_idx
        while sig_idx < len(all_signals) and all_signals[sig_idx][0] == today:
            date_str, sym, name, action, price, reason = all_signals[sig_idx]
            sig_idx += 1
            has_pos = held_qty.get(sym, 0) > 0

            if action == 'buy' and not has_pos and not in_cooldown:
                acc = paper.get_account(conn)
                amount = acc['cash'] * buy_ratio
                qty = int(amount / price / 100) * 100
                if qty >= 100:
                    res = paper.place_order(conn, sym, name, 'buy', price, qty, today)
                    if res.get('ok'):
                        n_buys += 1
                        held_qty[sym] = held_qty.get(sym, 0) + qty
            elif action == 'sell' and has_pos:
                qty = held_qty[sym]
                res = paper.place_order(conn, sym, name, 'sell', price, qty, today)
                if res.get('ok'):
                    n_sells += 1
                    held_qty[sym] = 0

        # ── 4c. 每日记录净值（用反查表，O(1) 查询）──
        def price_lookup(s, _today=today):
            return price_index.get(s, {}).get(_today)
        eq = paper.record_equity(conn, today, price_lookup=price_lookup)

        # ── 4d. 账户级回撤熔断（净值更新后判断，冷却期不重复触发）──
        if circuit_enabled and today_idx >= cooldown_until_idx:
            cur_value = eq['total_value']
            if cur_value > peak_value:
                peak_value = cur_value
            if peak_value > 0:
                dd_pct = (cur_value - peak_value) / peak_value * 100
                if dd_pct < -circuit_threshold_pct:
                    # 触发熔断：清仓所有持仓
                    for sym in list(held_qty.keys()):
                        qty = held_qty.get(sym, 0)
                        if qty <= 0:
                            continue
                        px = price_index.get(sym, {}).get(today)
                        if not px or px <= 0:
                            continue
                        c.execute("SELECT name FROM paper_positions WHERE symbol=?", (sym,))
                        row = c.fetchone()
                        pos_name = row[0] if row else ''
                        res = paper.place_order(conn, sym, pos_name, 'sell', px, qty, today)
                        if res.get('ok'):
                            n_sells += 1
                            n_circuit += 1
                            held_qty[sym] = 0
                    # 进入冷却期 + 重置峰值（避免冷却期一结束就再次触发）
                    cooldown_until_idx = today_idx + cooldown_n
                    peak_value = cur_value

    # 5. 统计
    summary = paper.get_summary(conn, price_lookup=lambda s: None, equity_days=9999, trade_limit=9999)
    acc = summary['account']
    stats = summary['stats']

    # 计算夏普比率（日收益率 -> 年化）
    equity = summary['equity']
    sharpe = 0.0
    if len(equity) >= 2:
        rets = []
        for i in range(1, len(equity)):
            prev = equity[i - 1]['total_value']
            cur = equity[i]['total_value']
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
        'universe': universe,
        'start_date': start_date,
        'end_date': end_date,
        'init_cash': init_cash,
        'summary': summary,
        'n_buys': n_buys,
        'n_sells': n_sells,
        'n_stop_loss': n_stop_loss,
        'n_circuit': n_circuit,
        'sharpe': round(sharpe, 3),
    }


# ════════════════════════════════════════════
# 策略对比持久化
# ════════════════════════════════════════════
def ensure_runs_table(conn):
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS paper_strategy_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            strategy_id TEXT NOT NULL,
            strategy_name TEXT,
            params_json TEXT,
            universe_json TEXT,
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
    # 增量兼容：旧表补字段
    for col in ('trades_json', 'positions_json'):
        try:
            c.execute(f"ALTER TABLE paper_strategy_runs ADD COLUMN {col} TEXT")
        except sqlite3.OperationalError:
            pass
    conn.commit()


def save_run(conn, run_result):
    """保存一次策略回测结果，返回 run_id。"""
    summary = run_result['summary']
    acc = summary['account']
    stats = summary['stats']
    c = conn.cursor()
    c.execute('''
        INSERT INTO paper_strategy_runs
        (strategy_id, strategy_name, params_json, universe_json, start_date, end_date,
         init_cash, final_value, return_pct, max_drawdown, sharpe, win_rate,
         n_trades, n_buys, n_sells, equity_json, trades_json, positions_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', (
        run_result['strategy_id'],
        run_result['strategy_name'],
        json.dumps(run_result['params'], ensure_ascii=False),
        json.dumps(run_result['universe'], ensure_ascii=False),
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


def list_runs(conn, limit=20):
    c = conn.cursor()
    c.execute('''
        SELECT id, run_at, strategy_id, strategy_name, params_json,
               start_date, end_date, init_cash, final_value, return_pct,
               max_drawdown, sharpe, win_rate, n_trades, n_buys, n_sells
        FROM paper_strategy_runs ORDER BY id DESC LIMIT ?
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


def get_run_equity(conn, run_id):
    """取某次回测的净值曲线。"""
    c = conn.cursor()
    c.execute("SELECT equity_json FROM paper_strategy_runs WHERE id=?", (run_id,))
    r = c.fetchone()
    if not r:
        return None
    return json.loads(r[0]) if r[0] else []


def get_run_detail(conn, run_id):
    """取某次回测的明细：净值、交易、持仓。"""
    c = conn.cursor()
    c.execute(
        "SELECT equity_json, trades_json, positions_json, strategy_name, params_json "
        "FROM paper_strategy_runs WHERE id=?",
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
