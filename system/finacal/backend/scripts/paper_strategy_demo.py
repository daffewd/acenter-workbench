#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""简单双均线 + RSI 策略 - 在模拟实盘（paper）中验证。

策略规则：
  买入：MA5 从下方上穿 MA20，且 RSI(14) < 70（避免高位追涨）
  卖出：MA5 从上方下穿 MA20，或 RSI(14) > 80（趋势走弱或超买）

标的选择：5 只蓝筹股（贵州茅台/平安银行/中国平安/宁德时代/五粮液）
回测区间：2023-01-01 ~ 2025-12-31（约 3 年）
资金管理：每次建仓用可用现金的 25%，留 20% 缓冲

通过 core.paper.place_order 直接调用模拟实盘下单接口，
所有交易会写入 paper_trades 表，前端"模拟实盘" tab 可见。
"""
import os
import sys
import sqlite3
import math
from datetime import datetime

# 让脚本能 import 项目内 core 模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.paper as paper

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       'data', 'stock_wealth.db')

# ─────────────────────────────────────────────
# 策略参数
# ─────────────────────────────────────────────
UNIVERSE = [
    ('600519', '贵州茅台'),
    ('000001', '平安银行'),
    ('601318', '中国平安'),
    ('300750', '宁德时代'),
    ('000858', '五粮液'),
]
START_DATE = '2023-01-01'
END_DATE = '2025-12-31'
INIT_CASH = 1_000_000.0
BUY_RATIO = 0.25       # 每次建仓用可用现金的 25%
MA_FAST = 10
MA_SLOW = 30
RSI_PERIOD = 14
RSI_BUY_MAX = 70       # 买入时 RSI 上限（避免追高）
RSI_SELL_MIN = 999     # 仅靠死叉卖出，RSI 不触发卖出（让策略更纯粹）


# ─────────────────────────────────────────────
# 指标计算
# ─────────────────────────────────────────────
def calc_ma(closes, n):
    """简单移动平均。返回与 closes 等长的 list，前 n-1 个为 None。"""
    out = [None] * len(closes)
    for i in range(n - 1, len(closes)):
        out[i] = sum(closes[i - n + 1: i + 1]) / n
    return out


def calc_rsi(closes, n=14):
    """Wilder RSI。"""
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
    rs = avg_gain / avg_loss if avg_loss > 0 else float('inf')
    out[n] = 100 - 100 / (1 + rs) if avg_loss > 0 else 100.0
    for i in range(n + 1, len(closes)):
        ch = closes[i] - closes[i - 1]
        g = max(ch, 0)
        l = max(-ch, 0)
        avg_gain = (avg_gain * (n - 1) + g) / n
        avg_loss = (avg_loss * (n - 1) + l) / n
        rs = avg_gain / avg_loss if avg_loss > 0 else float('inf')
        out[i] = 100 - 100 / (1 + rs) if avg_loss > 0 else 100.0
    return out


# ─────────────────────────────────────────────
# 拉取历史 K 线
# ─────────────────────────────────────────────
def load_klines(conn, symbol):
    """返回 [(date_str, close), ...] 升序。"""
    c = conn.cursor()
    c.execute(
        "SELECT date, close FROM qfq_daily WHERE symbol=? AND date>=? AND date<=? "
        "ORDER BY date ASC",
        (symbol, START_DATE, END_DATE),
    )
    return [(r[0], float(r[1])) for r in c.fetchall()]


# ─────────────────────────────────────────────
# 主流程
# ─────────────────────────────────────────────
def main():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row

    # 1. 重置模拟账户
    print(f"[1] 重置模拟账户，初始资金 {INIT_CASH:,.0f}")
    paper.reset_account(conn, INIT_CASH)

    # 2. 拉取所有标的的 K 线，构建按日期索引的行情字典
    print(f"[2] 加载 {len(UNIVERSE)} 只标的的 K 线数据...")
    klines = {}
    for sym, name in UNIVERSE:
        bars = load_klines(conn, sym)
        klines[sym] = bars
        print(f"    {sym} {name}: {len(bars)} 条 K 线")

    # 收集所有交易日（并集，升序）
    all_dates = sorted(set(d for bars in klines.values() for d, _ in bars))
    print(f"    交易日数：{len(all_dates)}  ({all_dates[0]} ~ {all_dates[-1]})")

    # 3. 预计算每只股票的 MA / RSI
    print("[3] 计算技术指标...")
    indicators = {}
    for sym, bars in klines.items():
        closes = [c for _, c in bars]
        dates = [d for d, _ in bars]
        ma_fast = calc_ma(closes, MA_FAST)
        ma_slow = calc_ma(closes, MA_SLOW)
        rsi = calc_rsi(closes, RSI_PERIOD)
        indicators[sym] = {
            'dates': dates, 'closes': closes,
            'ma_fast': ma_fast, 'ma_slow': ma_slow, 'rsi': rsi,
        }

    # 4. 遍历交易日，生成信号并下单
    print("[4] 开始回测...")
    n_buys = n_sells = 0
    for di, today in enumerate(all_dates):
        # 跳过前 MA_SLOW+RSI_PERIOD 天（指标未就绪）
        if di < max(MA_SLOW, RSI_PERIOD) + 2:
            continue

        for sym, name in UNIVERSE:
            ind = indicators[sym]
            if today not in ind['dates']:
                continue
            i = ind['dates'].index(today)
            if i < 2 or ind['ma_fast'][i] is None or ind['ma_slow'][i] is None:
                continue
            if ind['ma_fast'][i - 1] is None or ind['rsi'][i] is None:
                continue

            # 查现有持仓
            c = conn.cursor()
            c.execute("SELECT qty FROM paper_positions WHERE symbol=?", (sym,))
            row = c.fetchone()
            has_pos = row and row[0] > 0

            close = ind['closes'][i]
            ma_f, ma_s = ind['ma_fast'][i], ind['ma_slow'][i]
            ma_f_prev, ma_s_prev = ind['ma_fast'][i - 1], ind['ma_slow'][i - 1]
            rsi_now = ind['rsi'][i]

            # 金叉：昨日 MA5 <= MA20，今日 MA5 > MA20
            golden = ma_f_prev <= ma_s_prev and ma_f > ma_s
            # 死叉：昨日 MA5 >= MA20，今日 MA5 < MA20
            death = ma_f_prev >= ma_s_prev and ma_f < ma_s

            # 买入信号
            if golden and not has_pos and rsi_now < RSI_BUY_MAX:
                acc = paper.get_account(conn)
                amount = acc['cash'] * BUY_RATIO
                qty = int(amount / close / 100) * 100
                if qty >= 100:
                    res = paper.place_order(conn, sym, name, 'buy', close, qty, today)
                    if res.get('ok'):
                        n_buys += 1
                        print(f"  {today} 买入 {sym} {name} {qty}股 @ {close:.2f}  RSI={rsi_now:.1f}")

            # 卖出信号：死叉 或 RSI 超买
            if has_pos and (death or rsi_now > RSI_SELL_MIN):
                qty = row[0]
                res = paper.place_order(conn, sym, name, 'sell', close, qty, today)
                if res.get('ok'):
                    n_sells += 1
                    pnl = res.get('pnl', 0)
                    print(f"  {today} 卖出 {sym} {name} {qty}股 @ {close:.2f}  RSI={rsi_now:.1f}  盈亏 {pnl:+.2f}")

        # 每日记录净值（用当日收盘价估值）
        def price_lookup(s):
            bars = klines.get(s, [])
            for d, c in bars:
                if d == today:
                    return c
            return None
        paper.record_equity(conn, today, price_lookup=price_lookup)

    # 5. 输出统计
    print("\n[5] 回测结束，输出统计...")
    summary = paper.get_summary(conn, price_lookup=lambda s: None, equity_days=9999)
    acc = summary['account']
    stats = summary['stats']

    print("\n═══════════════════════════════════════════")
    print("  策略回测结果（模拟实盘 paper 账户）")
    print("═══════════════════════════════════════════")
    print(f"  回测区间：   {START_DATE} ~ {END_DATE}")
    print(f"  标的数：     {len(UNIVERSE)}")
    print(f"  初始资金：   {acc['init_cash']:,.2f}")
    print(f"  最终总资产： {acc['total_value']:,.2f}")
    print(f"  剩余现金：   {acc['cash']:,.2f}")
    print(f"  持仓市值：   {acc['position_value']:,.2f}")
    print(f"  ───────────────────────────────")
    print(f"  总收益率：   {acc['return_pct']:+.2f}%")
    print(f"  最大回撤：   {stats['max_drawdown']:.2f}%")
    print(f"  交易次数：   {stats['n_trades']} (买 {n_buys} / 卖 {n_sells})")
    print(f"  已平仓胜率： {stats['win_rate']*100:.1f}% (胜 {stats['wins']} / 负 {stats['losses']})")
    print(f"  已实现盈亏： {stats['realized_pnl']:+,.2f}")
    print("═══════════════════════════════════════════")

    # 6. 画收益曲线
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        import matplotlib.dates as mdates
        from datetime import datetime as dt

        # 配置中文字体（Windows 优先 Microsoft YaHei）
        plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'DejaVu Sans']
        plt.rcParams['axes.unicode_minus'] = False

        equity = summary['equity']
        dates = [dt.strptime(e['date'], '%Y-%m-%d') for e in equity]
        totals = [e['total_value'] for e in equity]
        returns = [e['return_pct'] for e in equity]

        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 8), sharex=True,
                                        gridspec_kw={'height_ratios': [2, 1]})
        # 总资产曲线
        ax1.plot(dates, totals, color='#2563eb', linewidth=1.5, label='总资产')
        ax1.axhline(INIT_CASH, color='#94a9c4', linestyle='--', linewidth=1, label='初始资金')
        ax1.fill_between(dates, INIT_CASH, totals,
                         where=[t >= INIT_CASH for t in totals],
                         color='rgba(226,59,82,0.15)' if False else (226/255, 59/255, 82/255, 0.12),
                         label='盈利区间')
        ax1.fill_between(dates, INIT_CASH, totals,
                         where=[t < INIT_CASH for t in totals],
                         color=(18/255, 163/255, 106/255, 0.12),
                         label='亏损区间')
        ax1.set_ylabel('总资产 (元)', fontsize=11)
        ax1.set_title(f'双均线+RSI 策略 - 模拟实盘回测  ({START_DATE} ~ {END_DATE})\n'
                      f'最终 {acc["total_value"]:,.0f} 元  收益 {acc["return_pct"]:+.2f}%  '
                      f'最大回撤 {stats["max_drawdown"]:.2f}%  胜率 {stats["win_rate"]*100:.1f}%',
                      fontsize=12)
        ax1.legend(loc='upper left', fontsize=9)
        ax1.grid(True, alpha=0.3)

        # 收益率曲线
        colors = ['#e23b52' if r >= 0 else '#12a36a' for r in returns]
        ax2.plot(dates, returns, color='#e23b52', linewidth=1.2, label='收益率%')
        ax2.axhline(0, color='#94a9c4', linestyle='-', linewidth=0.8)
        ax2.set_ylabel('收益率 (%)', fontsize=11)
        ax2.set_xlabel('日期', fontsize=11)
        ax2.legend(loc='upper left', fontsize=9)
        ax2.grid(True, alpha=0.3)
        ax2.xaxis.set_major_formatter(mdates.DateFormatter('%Y-%m'))
        ax2.xaxis.set_major_locator(mdates.MonthLocator(interval=3))
        fig.autofmt_xdate(rotation=30)

        plt.tight_layout()
        out_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                'scripts', 'paper_strategy_result.png')
        plt.savefig(out_path, dpi=120, bbox_inches='tight')
        print(f"\n[6] 收益曲线已保存：{out_path}")
        print(f"    也可在浏览器 http://127.0.0.1:57777/ 的'模拟实盘' tab 查看交互式净值曲线")
    except Exception as e:
        print(f"[6] 画图失败：{e}")

    conn.close()


if __name__ == '__main__':
    main()
