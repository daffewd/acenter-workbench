"""条件选股回测（东财式）。

基于 daily_snapshot 表做横截面筛选，按调仓周期滚动，等权持有 N 天，输出组合净值曲线。

成交口径（与单标的择时回测共用 ``core.trading_utils``）：
  - 按调仓日收盘价成交，买卖各计滑点
  - 100 股整手，按等权资金取整
  - 涨停不可买入（该股本期剔除），跌停卖不出（顺延至下一交易日，最多 5 日）
  - 停牌（当日无行情）不可买入
  - 佣金（含最低 5 元）+ 卖出印花税 + 过户费

TODO:
  - 支持市值/流通市值加权（当前仅等权）
  - 支持基准对比（沪深300）
  - 支持复杂条件（AND/OR 嵌套）
  - 缺日线指标（RSI/MA 等）暂不支持，待补充指标计算层
  - 止盈止损
"""
from __future__ import annotations
import sqlite3
from typing import Any

from core.performance import summarize
from core.trading_utils import (
    DEFAULT_INITIAL_CASH, LOT_SIZE, price_limit_ratio, normalize_cost_model,
)


# 允许的字段（daily_snapshot 列），白名单防 SQL 注入
ALLOWED_FIELDS = {
    "close", "pct_chg", "volume", "turnover", "turnover_rate",
    "vol_ratio", "amplitude", "pe", "pb", "mkt_cap", "circ_mc",
}
ALLOWED_OPS = {"<", "<=", ">", ">=", "==", "!="}


def _build_where(conditions: list[dict]) -> tuple[str, list]:
    """根据条件列表生成 SQL WHERE 子句和参数。

    Args:
        conditions: 形如 ``[{"field": "pe", "op": "<", "value": 20}, ...]``。

    Returns:
        ``(where_sql, params)``，where_sql 不含 "WHERE" 前缀。

    Raises:
        ValueError: 字段或运算符不在白名单内。
    """
    parts: list[str] = []
    params: list[Any] = []
    for c in conditions or []:
        f = c.get("field")
        op = c.get("op")
        v = c.get("value")
        if f not in ALLOWED_FIELDS:
            raise ValueError(f"非法字段: {f}")
        if op not in ALLOWED_OPS:
            raise ValueError(f"非法运算符: {op}")
        # SQLite 用 = 而非 ==
        sql_op = "=" if op == "==" else op
        parts.append(f"{f} IS NOT NULL AND {f} {sql_op} ?")
        params.append(v)
    if not parts:
        return "1=1", []
    return " AND ".join(parts), params


def _normalize_date(d: str) -> str:
    """将 ``YYYY-MM-DD`` 或 ``YYYYMMDD`` 统一为 ``YYYYMMDD``（与表中存储一致）。"""
    if not d:
        return ""
    return d.replace("-", "")


def _list_dates(conn: sqlite3.Connection, start: str, end: str) -> list[str]:
    """获取 [start, end] 之间 daily_snapshot 中出现过的所有日期（升序）。"""
    c = conn.cursor()
    c.execute(
        "SELECT DISTINCT date FROM daily_snapshot WHERE date>=? AND date<=? ORDER BY date",
        (_normalize_date(start), _normalize_date(end)),
    )
    return [r[0] for r in c.fetchall()]


def _to_dashed(d: str) -> str:
    """``YYYYMMDD`` → ``YYYY-MM-DD``（qfq_daily 用此格式）。"""
    if not d:
        return ""
    if "-" in d:
        return d
    if len(d) == 8:
        return f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    return d


def _check_qfq_coverage(conn: sqlite3.Connection, start: str, end: str) -> dict:
    """检查 qfq_daily 是否覆盖回测区间，用于前端提示数据不全。

    原来是一条 SELECT MIN(date), MAX(date), COUNT(DISTINCT date) FROM qfq_daily，
    在 1556 万行上把两个反模式叠到了一起：MIN+MAX 合写让 SQLite 放弃索引边界、
    扫完全部索引项（实测 38 秒），COUNT(DISTINCT date) 再叠 4.4 秒。改走日历表
    qfq_date_stats（每个交易日一行、5265 行）：三个值一次取全，实测 0.5 ms，
    且与原来完全等价（该表就是 GROUP BY date 算出来的）。
    """
    from core import recommender
    dates = recommender.trading_dates(conn)
    if dates:
        min_date, max_date, count = dates[0], dates[-1], len(dates)
    else:
        min_date, max_date, count = None, None, 0
    start_d = _to_dashed(start)
    end_d = _to_dashed(end)
    missing = bool((min_date and start_d and start_d < min_date) or (max_date and end_d and end_d > max_date))
    message = ""
    if missing:
        message = f"前复权日线数据不完整：当前 qfq_daily 覆盖 {min_date or '—'} ~ {max_date or '—'}，回测区间为 {start_d} ~ {end_d}，超出部分会使用最近已有收盘价，曲线可能出现横线。"
    return {
        "missing": missing,
        "message": message,
        "qfq_min_date": min_date,
        "qfq_max_date": max_date,
        "qfq_days": int(count or 0),
    }


def _get_close(conn: sqlite3.Connection, symbol: str, date: str) -> float | None:
    """从 qfq_daily 表中取指定日期收盘价；无该日则返回 None。"""
    c = conn.cursor()
    c.execute(
        "SELECT close FROM qfq_daily WHERE symbol=? AND date<=? ORDER BY date DESC LIMIT 1",
        (symbol, _to_dashed(date)),
    )
    row = c.fetchone()
    return float(row[0]) if row and row[0] is not None else None


def _get_close_exact(conn: sqlite3.Connection, symbol: str, date: str) -> float | None:
    """取指定日期当日收盘价；当日无行情（停牌/缺失）返回 None。"""
    c = conn.cursor()
    c.execute(
        "SELECT close FROM qfq_daily WHERE symbol=? AND date=? LIMIT 1",
        (symbol, _to_dashed(date)),
    )
    row = c.fetchone()
    return float(row[0]) if row and row[0] is not None else None


def _get_pct_chg(conn: sqlite3.Connection, symbol: str, date: str) -> float | None:
    """取 daily_snapshot 中该股当日涨跌幅（%）；无记录返回 None。"""
    c = conn.cursor()
    c.execute(
        "SELECT pct_chg FROM daily_snapshot WHERE date=? AND symbol=? LIMIT 1",
        (_normalize_date(date), symbol),
    )
    row = c.fetchone()
    return float(row[0]) if row and row[0] is not None else None


def preview_screener(
    get_db,
    conditions: list[dict],
    date: str | None = None,
    sort_field: str | None = None,
    sort_desc: bool = True,
    top_n: int = 10,
) -> dict:
    """在最近一个 daily_snapshot 日期上预览条件命中的股票数量与样例。

    Args:
        get_db: 工厂方法。
        conditions: 同 ``run_screener_backtest``。
        date: 指定日期（YYYY-MM-DD/YYYYMMDD）；为空则取最新可用日期。
        sort_field: 样例排序字段，默认 ``mkt_cap``。
        sort_desc: 默认降序。
        top_n: 样例返回条数。

    Returns:
        ``{"date": "20260612", "total": 1234, "sample": [{symbol,name,...}]}``。
    """
    if sort_field is not None and sort_field not in ALLOWED_FIELDS:
        raise ValueError(f"非法排序字段: {sort_field}")
    sort_field = sort_field or "mkt_cap"
    order_dir = "DESC" if sort_desc else "ASC"
    where_sql, where_params = _build_where(conditions)

    conn = get_db()
    c = conn.cursor()
    if date:
        snap_date = _normalize_date(date)
        c.execute("SELECT 1 FROM daily_snapshot WHERE date=? LIMIT 1", (snap_date,))
        if not c.fetchone():
            c.execute(
                "SELECT date FROM daily_snapshot WHERE date<=? ORDER BY date DESC LIMIT 1",
                (snap_date,),
            )
            row = c.fetchone()
            snap_date = row[0] if row else ""
    else:
        c.execute("SELECT MAX(date) FROM daily_snapshot")
        row = c.fetchone()
        snap_date = row[0] if row and row[0] else ""

    if not snap_date:
        return {"date": "", "total": 0, "sample": []}

    c.execute(
        f"SELECT COUNT(*) FROM daily_snapshot WHERE date=? AND {where_sql}",
        [snap_date, *where_params],
    )
    total = int(c.fetchone()[0] or 0)

    c.execute(
        f"SELECT symbol, name, {sort_field}, pe, pb, mkt_cap, pct_chg "
        f"FROM daily_snapshot WHERE date=? AND {where_sql} "
        f"ORDER BY {sort_field} IS NULL, {sort_field} {order_dir} LIMIT ?",
        [snap_date, *where_params, top_n],
    )
    rows = c.fetchall()
    sample = [
        {
            "symbol": r[0], "name": r[1], "sort_value": r[2],
            "pe": r[3], "pb": r[4], "mkt_cap": r[5], "pct_chg": r[6],
        }
        for r in rows
    ]
    return {"date": snap_date, "total": total, "sample": sample, "sort_field": sort_field}


def run_screener_backtest(
    get_db,
    conditions: list[dict],
    start: str,
    end: str,
    rebalance_days: int = 5,
    hold_days: int = 5,
    top_n: int = 10,
    sort_field: str | None = None,
    sort_desc: bool = True,
    cost_model: dict | None = None,
) -> dict:
    """运行条件选股回测。

    每隔 ``rebalance_days`` 个交易日筛选满足条件的股票，等权持有 ``hold_days`` 后
    平仓再重选，串成组合净值曲线。

    Args:
        get_db: 工厂方法，返回 sqlite3 连接（兼容现有架构）。
        conditions: 条件列表，见 ``_build_where``。
        start: 起始日期，格式 ``YYYY-MM-DD``（与 daily_snapshot.date 对齐）。
        end: 结束日期。
        rebalance_days: 调仓间隔（按 daily_snapshot 中实际出现的交易日计数）。
        hold_days: 持有天数。
        top_n: 每次最多选多少只股票。
        sort_field: 排序字段（白名单内），决定 Top N 的截取顺序。默认按市值降序。
        sort_desc: True 降序，False 升序。
        cost_model: 成本参数；``{"enabled": false}`` 可关闭全部成本。

    Returns:
        ``{"equity": [...], "metrics": {...}, "trades": [...], "cost_model": {...}}``。

    Raises:
        ValueError: 条件非法或日期无效。
    """
    if sort_field is not None and sort_field not in ALLOWED_FIELDS:
        raise ValueError(f"非法排序字段: {sort_field}")
    sort_field = sort_field or "mkt_cap"
    order_dir = "DESC" if sort_desc else "ASC"
    cm = normalize_cost_model(cost_model)

    where_sql, where_params = _build_where(conditions)

    conn = get_db()
    data_coverage = _check_qfq_coverage(conn, start, end)
    dates = _list_dates(conn, start, end)
    if not dates:
        return {"equity": [], "metrics": {}, "trades": [], "data_coverage": data_coverage, "msg": "区间内无快照数据"}

    equity: list[dict] = []
    trades: list[dict] = []
    nav = 1.0  # 调仓边界处的累计净值
    total_fees = 0.0
    slippage_cost = 0.0
    blocked_buys = 0
    deferred_sells = 0

    i = 0
    while i < len(dates):
        rebal_date = dates[i]
        # 选股
        c = conn.cursor()
        sql = (
            f"SELECT symbol, name, {sort_field}, pct_chg FROM daily_snapshot "
            f"WHERE date=? AND {where_sql} "
            f"ORDER BY {sort_field} IS NULL, {sort_field} {order_dir} LIMIT ?"
        )
        c.execute(sql, [rebal_date, *where_params, top_n])
        picks = c.fetchall()

        # 卖出日：i + hold_days
        sell_idx = min(i + hold_days, len(dates) - 1)

        # 建仓：涨停买不到、当日停牌无行情则剔除
        held: list[dict] = []
        for sym, name, _, pct in picks:
            if pct is not None and pct >= price_limit_ratio(sym) * 100 - 0.2:
                blocked_buys += 1
                continue
            buy_px = _get_close_exact(conn, sym, rebal_date)
            if not buy_px or buy_px <= 0:
                continue
            held.append({"symbol": sym, "name": name, "buy_px": buy_px})

        # 日级净值：从 rebal_date 到 sell_date，每日按等权计算与买入价之比
        nav_start = nav
        period_points: list[dict] = []
        for j in range(i, sell_idx + 1):
            d = dates[j]
            if not held:
                # 该期空仓：净值不变
                pt = {"date": d, "value": nav_start, "picks": 0}
            else:
                day_rets = []
                for h in held:
                    px = _get_close(conn, h["symbol"], d)
                    if px and h["buy_px"] > 0:
                        day_rets.append(px / h["buy_px"] - 1.0)
                if day_rets:
                    avg = sum(day_rets) / len(day_rets)
                    pt = {"date": d, "value": nav_start * (1.0 + avg), "picks": len(held)}
                else:
                    pt = {"date": d, "value": nav_start, "picks": len(held)}
            equity.append(pt)
            period_points.append(pt)

        # 期末卖出：跌停/停牌顺延（最多 5 个交易日），并按成交模型扣成本
        notional = DEFAULT_INITIAL_CASH / max(len(held), 1)
        period_returns: list[float] = []
        for h in held:
            sid, defer = _resolve_sell_idx(conn, h["symbol"], dates, sell_idx, max_defer=5)
            deferred_sells += defer
            sell_raw = _get_close_exact(conn, h["symbol"], dates[sid]) or _get_close(conn, h["symbol"], dates[sid])
            if not sell_raw or h["buy_px"] <= 0:
                continue

            buy_px = cm.buy_price(h["buy_px"])
            sell_px = cm.sell_price(sell_raw)
            # 高价股按等权资金买不起一手时，按一手名义金额计成本，避免费用被漏算
            notional_eff = max(notional, buy_px * LOT_SIZE)
            shares = max(int(notional_eff / buy_px / LOT_SIZE) * LOT_SIZE, LOT_SIZE)
            buy_amount = shares * buy_px
            sell_amount = shares * sell_px
            buy_fee = cm.buy_fee(buy_amount)
            sell_fee = cm.sell_fee(sell_amount)
            net_ret = (sell_amount - sell_fee - buy_amount - buy_fee) / (buy_amount + buy_fee)
            total_fees += buy_fee + sell_fee
            slippage_cost += abs(buy_px - h["buy_px"]) * shares + abs(sell_raw - sell_px) * shares

            period_returns.append(net_ret)
            trades.append({
                "rebal_date": rebal_date, "sell_date": dates[sid],
                "symbol": h["symbol"], "name": h["name"],
                "buy": round(h["buy_px"], 4), "sell": round(sell_raw, 4),
                "shares": shares, "buy_fee": round(buy_fee, 2), "sell_fee": round(sell_fee, 2),
                "gross_ret": round((sell_raw - h["buy_px"]) / h["buy_px"], 4),
                "ret": round(net_ret, 4),
            })

        if period_returns:
            avg_net = sum(period_returns) / len(period_returns)
            new_nav = nav_start * (1.0 + avg_net)
            # 把期内日曲线按成本后的终值重标，避免调仓日净值跳变
            raw_end = period_points[-1]["value"] / nav_start - 1.0 if nav_start > 0 else 0.0
            factor = (1.0 + avg_net) / (1.0 + raw_end) if (1.0 + raw_end) > 0 else 1.0
            if abs(factor - 1.0) > 1e-12:
                for pt in period_points:
                    pt["value"] = round(pt["value"] * factor, 6)
            nav = new_nav
        # else nav 保持不变

        i += rebalance_days

    # 同一天可能因「卖出当日 = 下一期 rebal 当日」被记录两次，去重保留最后值
    if equity:
        dedup: dict[str, dict] = {}
        for e in equity:
            dedup[e["date"]] = e
        equity = [dedup[d] for d in sorted(dedup.keys())]

    metrics = _calc_metrics(equity)
    metrics["total_trades"] = len(trades)
    metrics["periods"] = len(equity)
    metrics["total_fees"] = round(total_fees, 2)
    metrics["slippage_cost"] = round(slippage_cost, 2)
    metrics["blocked_buys"] = blocked_buys
    metrics["deferred_sells"] = deferred_sells
    return {
        "equity": equity, "metrics": metrics, "trades": trades[:200],
        "data_coverage": data_coverage, "cost_model": cm.to_dict(),
        "execution": "调仓日收盘成交；T+1；100 股整手；涨停不买/跌停停牌顺延卖出",
    }


def _resolve_sell_idx(
    conn: sqlite3.Connection, symbol: str, dates: list[str], sell_idx: int, max_defer: int = 5,
) -> tuple[int, int]:
    """跌停或停牌时把卖出日顺延，返回 (最终卖出下标, 顺延次数)。"""
    sid = sell_idx
    defer = 0
    limit_pct = price_limit_ratio(symbol) * 100
    while sid < len(dates) - 1 and defer < max_defer:
        px = _get_close_exact(conn, symbol, dates[sid])
        pct = _get_pct_chg(conn, symbol, dates[sid])
        limit_down = pct is not None and pct <= -limit_pct + 0.2
        if px is not None and not limit_down:
            break
        sid += 1
        defer += 1
    return sid, defer


def _calc_metrics(equity: list[dict]) -> dict:
    """从净值曲线计算绩效指标（与择时回测共用 ``core.performance``）。"""
    if not equity:
        return {}
    perf = summarize(
        [e["value"] for e in equity],
        [e.get("date") for e in equity],
    )
    return {
        "total_return": round(perf["total_return"], 4),
        "max_drawdown": round(perf["max_drawdown"], 4),
        "sharpe": perf["sharpe"],
        "annual_return": round(perf["annual_return"], 4),
        "volatility": round(perf["volatility"], 4),
        "sortino": perf["sortino"],
        "calmar": perf["calmar"],
        "win_rate": perf["win_rate"],
        "max_drawdown_days": perf["max_drawdown_days"],
        "monthly_returns": perf["monthly_returns"],
    }
