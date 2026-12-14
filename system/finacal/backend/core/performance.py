"""回测绩效指标（零外部依赖）。

quantstats 在当前环境无法从 PyPI 安装（SSL 握手失败），因此按 quantstats
常用口径自实现，字段命名与其保持一致，后续若装上 quantstats 可直接替换。

指标：总收益、年化收益（CAGR）、年化波动、夏普、Sortino、Calmar、
最大回撤、最长回撤天数、日胜率、月度收益。缺失数据时返回零值而非报错。
"""

from __future__ import annotations

import math
from datetime import date, datetime

TRADING_DAYS = 252


def _pct(a: float, b: float) -> float:
    return (a - b) / b if b else 0.0


def _month_key(raw) -> str:
    """把 ``YYYY-MM-DD`` 或 ``YYYYMMDD`` 统一成 ``YYYY-MM``。"""
    s = str(raw or "")
    if len(s) >= 7 and s[4] == "-":
        return s[:7]
    if len(s) >= 6 and s[:6].isdigit():
        return f"{s[:4]}-{s[4:6]}"
    return ""


def _parse_date(raw) -> date | None:
    s = str(raw or "")
    for fmt, n in (("%Y-%m-%d", 10), ("%Y%m%d", 8)):
        try:
            return datetime.strptime(s[:n], fmt).date()
        except ValueError:
            continue
    return None


def daily_returns(values: list[float]) -> list[float]:
    """由净值序列计算逐日收益率。"""
    return [
        _pct(values[i], values[i - 1])
        for i in range(1, len(values))
        if values[i - 1] and values[i - 1] > 0
    ]


def max_drawdown(values: list[float]) -> tuple[float, int]:
    """返回 (最大回撤, 最长回撤持续交易日数)。"""
    if not values:
        return 0.0, 0
    peak = values[0]
    peak_idx = 0
    worst = 0.0
    worst_span = 0
    for i, v in enumerate(values):
        if v > peak:
            peak, peak_idx = v, i
        dd = (peak - v) / peak if peak > 0 else 0.0
        if dd > worst:
            worst = dd
            worst_span = i - peak_idx
    return worst, worst_span


def monthly_returns(values: list[float], dates: list[str] | None) -> dict[str, float]:
    """按自然月汇总收益率（键为 ``YYYY-MM``）。"""
    if not dates or len(dates) != len(values):
        return {}
    month_end: dict[str, float] = {}
    for d, v in zip(dates, values):
        key = _month_key(d)
        if key:
            month_end[key] = v  # 同月后出现的覆盖前面的，最终留下月末净值
    out: dict[str, float] = {}
    prev = None
    for key in sorted(month_end):
        cur = month_end[key]
        if prev is not None and prev > 0:
            out[key] = round(cur / prev - 1.0, 6)
        prev = cur
    return out


def summarize(values: list[float], dates: list[str] | None = None) -> dict:
    """汇总绩效指标。

    Args:
        values: 净值序列（首日≈1.0 或任意正数）。
        dates: 与 values 等长的日期序列，用于月度收益；可为空。

    Returns:
        指标字典；数据不足时返回 ``{"insufficient": True, ...零值}``。
    """
    values = [float(v) for v in (values or []) if v is not None and v > 0]
    if len(values) < 2:
        return {
            "insufficient": True, "total_return": 0.0, "annual_return": 0.0,
            "volatility": 0.0, "sharpe": 0.0, "sortino": 0.0, "calmar": 0.0,
            "max_drawdown": 0.0, "max_drawdown_days": 0, "win_rate": 0.0,
            "monthly_returns": {},
        }

    rets = daily_returns(values)
    n = len(values)
    total = values[-1] / values[0] - 1.0

    # 年化收益（CAGR）：有日期时按真实日历跨度折算，否则按交易日折算
    span_days = 0
    if dates and len(dates) == len(values):
        d0, d1 = _parse_date(dates[0]), _parse_date(dates[-1])
        if d0 and d1 and d1 > d0:
            span_days = (d1 - d0).days
    if span_days > 0:
        annual = (values[-1] / values[0]) ** (365.25 / span_days) - 1.0
    else:
        annual = (values[-1] / values[0]) ** (TRADING_DAYS / max(n - 1, 1)) - 1.0

    mean = sum(rets) / len(rets) if rets else 0.0
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1) if len(rets) > 1 else 0.0
    std = math.sqrt(var)
    vol = std * math.sqrt(TRADING_DAYS)
    sharpe = (mean / std * math.sqrt(TRADING_DAYS)) if std > 0 else 0.0

    downside = [min(r, 0.0) for r in rets]
    dstd = math.sqrt(sum(x * x for x in downside) / len(downside)) if downside else 0.0
    sortino = (mean / dstd * math.sqrt(TRADING_DAYS)) if dstd > 0 else 0.0

    mdd, mdd_days = max_drawdown(values)
    calmar = (annual / mdd) if mdd > 0 else 0.0

    win_rate = sum(1 for r in rets if r > 0) / len(rets) if rets else 0.0

    return {
        "insufficient": False,
        "total_return": round(total, 6),
        "annual_return": round(annual, 6),
        "volatility": round(vol, 6),
        "sharpe": round(sharpe, 3),
        "sortino": round(sortino, 3),
        "calmar": round(calmar, 3),
        "max_drawdown": round(mdd, 6),
        "max_drawdown_days": int(mdd_days),
        "win_rate": round(win_rate, 4),
        "monthly_returns": monthly_returns(values, dates),
    }


def summarize_equity(equity: list[dict], value_key: str = "value") -> dict:
    """从 ``[{"date":..., "value":...}]`` 形式的净值曲线计算指标。"""
    values: list[float] = []
    dates: list[str] = []
    for e in equity or []:
        v = e.get(value_key) if isinstance(e, dict) else None
        if v is None:
            continue
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        if fv <= 0:
            continue
        values.append(fv)
        dates.append(str(e.get("date") or e.get("run_at") or ""))
    return summarize(values, dates if all(dates) else None)
