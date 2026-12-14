# -*- coding: utf-8 -*-
"""Lightweight market context helpers.

This borrows the "Market Light" and normalized decision-signal ideas from the
daily_stock_analysis project, but keeps finacal dependency-light and
deterministic.
"""

import time
from datetime import datetime


def _clamp(value, lo=0, hi=100):
    try:
        value = float(value)
    except (TypeError, ValueError):
        value = 0
    return max(lo, min(hi, value))


def _dimension(score, available):
    return {"score": int(round(_clamp(score))), "available": bool(available)}


def _pct_to_score(pct, neutral=50, scale=8):
    if pct is None:
        return neutral
    return _clamp(neutral + float(pct) * scale)


def _status(score):
    if score >= 66:
        return "green", "偏暖", "可进攻"
    if score <= 40:
        return "red", "偏冷", "控风险"
    return "yellow", "震荡", "轻仓观察"


def build_market_light_snapshot(indices=None, sectors=None, limit_ups=None, trade_date=None):
    """Build a simple CN market temperature snapshot.

    Args:
        indices (list[dict]): index quote rows with change_pct.
        sectors (list[dict]): sector rows with change_pct/up_count/down_count.
        limit_ups (list[dict]): limit-up rows.
        trade_date (str | None): YYYY-MM-DD; defaults to today.

    Returns:
        dict: Market Light snapshot with score, status, dimensions and reasons.
    """
    index_available = indices is not None
    sector_available = sectors is not None
    limit_available = limit_ups is not None
    indices = indices or []
    sectors = sectors or []
    limit_ups = limit_ups or []
    trade_date = trade_date or datetime.now().strftime("%Y-%m-%d")

    cn_indices = [
        row for row in indices
        if str(row.get("symbol")) in ("000001", "399001", "399006", "000300")
        and row.get("change_pct") is not None
    ]
    if cn_indices:
        avg_index_pct = sum(float(row.get("change_pct") or 0) for row in cn_indices) / len(cn_indices)
        index_score = _pct_to_score(avg_index_pct, scale=10)
    else:
        avg_index_pct = None
        index_score = 50

    breadth_rows = [row for row in sectors if row.get("up_count") is not None and row.get("down_count") is not None]
    if breadth_rows:
        up_total = sum(float(row.get("up_count") or 0) for row in breadth_rows)
        down_total = sum(float(row.get("down_count") or 0) for row in breadth_rows)
        breadth_ratio = up_total / (up_total + down_total) if up_total + down_total > 0 else 0.5
        breadth_score = _clamp(breadth_ratio * 100)
    else:
        up_total = down_total = None
        breadth_ratio = None
        breadth_score = 50

    if limit_ups:
        first_board = sum(1 for row in limit_ups if int(row.get("zbc") or 1) <= 1)
        multi_board = len(limit_ups) - first_board
        limit_score = _clamp(35 + min(len(limit_ups), 120) * 0.35 + min(multi_board, 30) * 1.2)
    else:
        first_board = multi_board = 0
        limit_score = 35 if limit_available else 50

    weights = []
    for score, available, weight in (
        (index_score, index_available and bool(cn_indices), 0.35),
        (breadth_score, sector_available and bool(breadth_rows), 0.40),
        (limit_score, limit_available, 0.25),
    ):
        if available:
            weights.append((score, weight))
    if weights:
        total_weight = sum(weight for _, weight in weights)
        score = sum(score * weight for score, weight in weights) / total_weight
    else:
        score = 50

    status, temperature_label, guidance_label = _status(score)
    reasons = []
    if avg_index_pct is not None:
        reasons.append("主要指数平均涨跌幅 {:+.2f}%".format(avg_index_pct))
    if breadth_ratio is not None:
        reasons.append("行业上涨占比 {:.1f}%".format(breadth_ratio * 100))
    if limit_available:
        reasons.append("涨停 {} 只，连板 {} 只".format(len(limit_ups), multi_board))
    if not reasons:
        reasons.append("核心市场数据暂不可用，按中性处理")

    quality_parts = [
        index_available and bool(cn_indices),
        sector_available and bool(breadth_rows),
        limit_available,
    ]
    available_count = sum(1 for ok in quality_parts if ok)
    if available_count == len(quality_parts):
        data_quality = "ok"
    elif available_count:
        data_quality = "partial"
    else:
        data_quality = "unavailable"

    return {
        "region": "cn",
        "trade_date": trade_date,
        "status": status,
        "score": int(round(_clamp(score))),
        "label": "{}/100（{}，{}）".format(int(round(_clamp(score))), temperature_label, guidance_label),
        "temperature_label": temperature_label,
        "guidance": guidance_label,
        "reasons": reasons,
        "dimensions": {
            "breadth": _dimension(breadth_score, sector_available and bool(breadth_rows)),
            "index": _dimension(index_score, index_available and bool(cn_indices)),
            "limit": _dimension(limit_score, limit_available),
        },
        "data_quality": data_quality,
        "ts": int(time.time()),
    }


def _decision_from_score(score):
    if score >= 70:
        return "buy", "买入观察"
    if score >= 58:
        return "watch", "偏多观察"
    if score <= 35:
        return "sell", "卖出/规避"
    if score <= 45:
        return "reduce", "减仓观察"
    return "hold", "持有/等待"


def _position_hint(action, market_score):
    if action in ("sell", "reduce"):
        return "轻仓或降低暴露"
    if action == "buy":
        if market_score >= 66:
            return "可分批试仓"
        if market_score <= 40:
            return "只保留小仓试错"
        return "等待放量确认后试仓"
    if action == "watch":
        return "观察回踩和量能"
    return "保持纪律，不追涨"


def build_decision_signal(symbol, name, market, signal_label, score, breakdown=None,
                          market_light=None, moneyflow_raw=None):
    """Normalize finacal composite signal into a decision payload."""
    breakdown = breakdown or {}
    market_light = market_light or {}
    score = int(round(_clamp(score)))
    market_score = int(market_light.get("score") or 50)
    action, action_label = _decision_from_score(score)

    risk_flags = []
    if market_score <= 40 and action in ("buy", "watch"):
        risk_flags.append("大盘温度偏冷，降低信号置信度")
    if moneyflow_raw and float(moneyflow_raw.get("netamount") or 0) < 0 and action in ("buy", "watch"):
        risk_flags.append("主力资金净流出")
    rsi = ((breakdown.get("rsi") or {}).get("value"))
    if rsi is not None and rsi > 80:
        risk_flags.append("RSI 进入高位")
    if rsi is not None and rsi < 20:
        risk_flags.append("RSI 过低，可能仍在弱势")

    confidence = score
    if market_score <= 40 and action in ("buy", "watch"):
        confidence -= 12
    if risk_flags:
        confidence -= min(len(risk_flags) * 5, 15)
    confidence = int(round(_clamp(confidence)))

    return {
        "symbol": symbol,
        "name": name,
        "market": market,
        "raw_signal": signal_label,
        "score": score,
        "action": action,
        "action_label": action_label,
        "confidence": confidence,
        "position_hint": _position_hint(action, market_score),
        "risk_flags": risk_flags,
        "market_light": {
            "score": market_score,
            "status": market_light.get("status", "yellow"),
            "label": market_light.get("label", ""),
        },
        "breakdown": breakdown,
        "moneyflow_raw": moneyflow_raw,
        "ts": int(time.time()),
    }
