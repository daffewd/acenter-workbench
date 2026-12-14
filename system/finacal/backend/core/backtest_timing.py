"""单标的择时回测。

输入：股票代码 + 区间 + 策略 + 参数。基于 qfq_daily 日线，纯 Python 实现常用择时策略，
输出资金曲线、买卖点、关键指标。

成交口径（与条件选股回测共用 ``core.trading_utils``）：
  - 信号在收盘生成，次日开盘成交（避免未来函数）
  - T+1：当日买入次日才能卖出
  - 100 股整手，按可用现金取整
  - 涨停不成交（买单顺延），跌停不成交（卖单顺延）
  - 佣金（含最低 5 元）+ 卖出印花税 + 过户费 + 滑点

TODO:
  - 加入更多策略（MACD/RSI/布林带）
  - 加入参数网格扫描（VectorBT 风格）
  - 多标的组合回测
"""
from __future__ import annotations
from typing import Callable

from core.performance import summarize
from core.trading_utils import (
    DEFAULT_INITIAL_CASH, affordable_lot_shares, is_limit_down, is_limit_up,
    normalize_cost_model,
)


def _ma(arr: list[float], period: int) -> list[float | None]:
    """简单移动平均。"""
    out: list[float | None] = []
    for i in range(len(arr)):
        if i + 1 < period:
            out.append(None)
        else:
            out.append(sum(arr[i - period + 1: i + 1]) / period)
    return out


def strat_double_ma(closes: list[float], fast: int = 10, slow: int = 30) -> list[int]:
    """双均线策略：返回每日仓位信号（1=持仓，0=空仓）。

    Args:
        closes: 收盘价序列。
        fast: 快线周期。
        slow: 慢线周期。

    Returns:
        长度同 closes 的 0/1 列表。

    Raises:
        ValueError: 数据长度小于 slow 时抛出。
    """
    if len(closes) < slow:
        raise ValueError(f"数据长度 {len(closes)} 小于慢线周期 {slow}")
    f = _ma(closes, fast)
    s = _ma(closes, slow)
    pos = 0
    out: list[int] = []
    for i in range(len(closes)):
        if f[i] is None or s[i] is None:
            out.append(0)
            continue
        # 金叉 → 开仓；死叉 → 平仓
        if pos == 0 and f[i] > s[i] and (f[i - 1] is not None and s[i - 1] is not None and f[i - 1] <= s[i - 1]):
            pos = 1
        elif pos == 1 and f[i] < s[i] and (f[i - 1] is not None and s[i - 1] is not None and f[i - 1] >= s[i - 1]):
            pos = 0
        out.append(pos)
    return out


STRATEGIES: dict[str, Callable] = {
    "double_ma": strat_double_ma,
}


def run_timing_backtest(
    get_kline,
    symbol: str,
    strategy: str = "double_ma",
    params: dict | None = None,
    days: int = 500,
    cost_model: dict | None = None,
    initial_cash: float = DEFAULT_INITIAL_CASH,
) -> dict:
    """运行单标的择时回测。

    Args:
        get_kline: 取 K 线的工厂函数（来自 data_service.get_kline）。
        symbol: 股票代码。
        strategy: 策略 ID（见 ``STRATEGIES``）。
        params: 策略参数字典。
        days: 取多少根 K 线。
        cost_model: 成本参数（见 ``trading_utils.normalize_cost_model``），
            为空则用默认 A 股口径；``{"enabled": false}`` 可关闭全部成本。
        initial_cash: 初始资金。

    Returns:
        ``{"equity": [...], "trades": [...], "metrics": {...}, "kline": [...],
        "cost_model": {...}}``。

    Raises:
        ValueError: 策略不存在或数据不足。
    """
    if strategy not in STRATEGIES:
        raise ValueError(f"未知策略: {strategy}")
    params = params or {}
    cm = normalize_cost_model(cost_model)
    bars = get_kline(symbol, days)
    if not bars or len(bars) < 30:
        raise ValueError(f"数据不足: 仅 {len(bars) if bars else 0} 根")

    initial_cash = float(initial_cash or DEFAULT_INITIAL_CASH)
    dates = [b["date"] for b in bars]
    closes = [float(b["close"]) for b in bars]
    opens = [float(b.get("open") or b["close"]) for b in bars]
    signals = STRATEGIES[strategy](closes, **params)

    cash = initial_cash
    shares = 0
    entry: dict | None = None      # 当前持仓：{date, px, shares, amount, fee, idx}
    pending: int | None = None     # 待次日开盘执行的委托：1 买 / 0 卖
    trades: list[dict] = []
    equity: list[dict] = []
    total_fees = 0.0
    slippage_cost = 0.0
    deferred_orders = 0

    for i in range(len(bars)):
        raw_open = opens[i]
        prev_close = closes[i - 1] if i > 0 else None

        # ① 开盘执行昨日收盘生成的委托
        if pending == 1 and shares == 0:
            if is_limit_up(raw_open, prev_close, symbol):
                deferred_orders += 1          # 涨停买不到，顺延
            else:
                qty = affordable_lot_shares(cash, raw_open, cm)
                if qty > 0:
                    px = cm.buy_price(raw_open)
                    amount = qty * px
                    fee = cm.buy_fee(amount)
                    cash -= amount + fee
                    shares = qty
                    total_fees += fee
                    slippage_cost += abs(px - raw_open) * qty
                    entry = {"date": dates[i], "px": px, "shares": qty,
                             "amount": amount, "fee": fee, "idx": i}
                pending = None
        elif pending == 0 and shares > 0:
            if entry and i <= entry["idx"]:
                pass                          # T+1：当日买入不可卖
            elif is_limit_down(raw_open, prev_close, symbol):
                deferred_orders += 1          # 跌停卖不出，顺延
            else:
                px = cm.sell_price(raw_open)
                amount = shares * px
                fee = cm.sell_fee(amount)
                proceeds = amount - fee
                cash += proceeds
                total_fees += fee
                slippage_cost += abs(px - raw_open) * shares
                cost_basis = (entry["amount"] + entry["fee"]) if entry else amount
                pnl = proceeds - cost_basis
                trades.append({
                    "buy_date": entry["date"] if entry else "",
                    "buy_px": round(entry["px"], 4) if entry else 0.0,
                    "shares": shares,
                    "buy_fee": round(entry["fee"], 2) if entry else 0.0,
                    "sell_date": dates[i],
                    "sell_px": round(px, 4),
                    "sell_fee": round(fee, 2),
                    "ret": round(pnl / cost_basis, 4) if cost_basis else 0.0,
                    "pnl": round(pnl, 2),
                })
                shares = 0
                entry = None
                pending = None

        # ② 收盘按市值记录净值
        equity.append({
            "date": dates[i],
            "value": round((cash + shares * closes[i]) / initial_cash, 6),
            "pos": 1 if shares else 0,
        })

        # ③ 收盘后按信号生成次日委托
        want = signals[i]
        cur = 1 if shares > 0 else 0
        if want != cur:
            pending = want
        elif pending is not None and pending != want:
            pending = None

    perf = summarize([e["value"] for e in equity], dates)
    win = sum(1 for t in trades if t["ret"] > 0)
    metrics = {
        "total_return": round(perf["total_return"], 4),
        "max_drawdown": round(perf["max_drawdown"], 4),
        "sharpe": perf["sharpe"],
        "win_rate": round(win / len(trades), 3) if trades else 0.0,
        "trade_count": len(trades),
        "annual_return": round(perf["annual_return"], 4),
        "volatility": round(perf["volatility"], 4),
        "sortino": perf["sortino"],
        "calmar": perf["calmar"],
        "max_drawdown_days": perf["max_drawdown_days"],
        "monthly_returns": perf["monthly_returns"],
        "total_fees": round(total_fees, 2),
        "slippage_cost": round(slippage_cost, 2),
        "deferred_orders": deferred_orders,
    }
    # 仅返回最近 250 根 kline 做前端绘图
    return {
        "equity": equity,
        "trades": trades,
        "metrics": metrics,
        "kline": bars[-250:],
        "cost_model": cm.to_dict(),
        "execution": "信号收盘生成，次日开盘成交；T+1；100 股整手；涨跌停/停牌不成交",
        "initial_cash": initial_cash,
        "final_value": round(cash + shares * closes[-1], 2),
    }
