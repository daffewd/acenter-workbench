# -*- coding: utf-8 -*-
"""筹码分布（成本分布）计算 —— 东方财富「筹码分布」图的本地实现。

东财的手机版筹码图是右侧一列横向红绿柱：横条长度 = 该价位沉淀的筹码量，
「套牢」（成本高于现价）画绿、 「获利」（成本低于现价）画红，界面还会给
获利比例 / 平均成本 / 90% 成本区间 / 集中度四个数字。

东财具体算法没有公开，业界通行的做法是「三角分布 + 换手衰减」：
1. 取最近 N 根日K，逐根算当日换手率 t = 成交量 / 流通股本；
2. 老筹码按 (1 - t) 衰减（当天有 t 比例的筹码换了手）；
3. 新增的 t 部分筹码认为分布在当日 [最低, 最高] 区间内，峰值在当日均价，
   即一个三角分布（越靠近均价成交越密集）；
4. 迭代到最后一天，得到价格 → 筹码量的直方图。

⚖️ 所以：形态和东财高度一致，但数值**不可能逐点相同**（流通股本按当前值
近似、历史不复权、峰值位置自定义）。这是估算模型，不是复刻东财私有算法。
"""

BINS = 60          # 价格分档数（东财视觉上大致 50~80 档，60 档横条间隙刚好）
DEFAULT_BARS = 250  # 默认回看根数（约一年交易日）


def _tri_weights(low, high, mid, centers):
    """三角分布：支撑区间 [low, high]，峰值在 mid。返回与 centers 等长的权重。"""
    n = len(centers)
    out = [0.0] * n
    if high <= low:
        # 一字板/无振幅：全部压在单点上，取最近的档
        k = min(range(n), key=lambda i: abs(centers[i] - mid))
        out[k] = 1.0
        return out
    left = max(mid - low, 1e-9)
    right = max(high - mid, 1e-9)
    total = 0.0
    for i, p in enumerate(centers):
        if p < low or p > high:
            continue
        w = (p - low) / left if p <= mid else (high - p) / right
        if w > 0:
            out[i] = w
            total += w
    if total <= 0:
        k = min(range(n), key=lambda i: abs(centers[i] - mid))
        out[k] = 1.0
        return out
    return [w / total for w in out]


def compute_chips(bars, free_shares, price=None, bins=BINS, lookback=DEFAULT_BARS):
    """算筹码分布。

    Args:
        bars: 日K 升序 [{date, open, close, high, low, volume}, ...]
        free_shares: 流通股本（股）。<=0 视为拿不到，返回 ok=False。
        price: 现价（默认取最后一根 close）；用于判获利/套牢与获利比例。
        bins: 价格分档数。
        lookback: 只用最近多少根。

    Returns:
        dict: {ok, buckets:[{p, w, profit}], stats:{...}, bars_used, note}
    """
    try:
        free_shares = float(free_shares or 0)
    except (TypeError, ValueError):
        free_shares = 0.0
    bars = [b for b in (bars or []) if b and b.get("close")]
    if free_shares <= 0:
        return {"ok": False, "buckets": [], "stats": None, "bars_used": 0,
                "note": "缺流通股本，无法算筹码（该标的没有流通市值数据）"}
    if len(bars) < 20:
        return {"ok": False, "buckets": [], "stats": None, "bars_used": len(bars),
                "note": "日K不足 20 根，筹码分布不可靠"}

    used = bars[-int(lookback):]
    lows = [min(b.get("low") or b["close"], b["close"]) for b in used]
    highs = [max(b.get("high") or b["close"], b["close"]) for b in used]
    pmax, pmin = max(highs), min(lows)
    if pmax <= pmin:
        return {"ok": False, "buckets": [], "stats": None, "bars_used": len(used),
                "note": "价格区间退化，无法分档"}
    step = (pmax - pmin) / (bins - 1)
    centers = [pmin + step * i for i in range(bins)]

    chips = [0.0] * bins
    for b, lo, hi in zip(used, lows, highs):
        try:
            vol = float(b.get("volume") or 0)
        except (TypeError, ValueError):
            vol = 0.0
        t = vol / free_shares
        # 换手率夹在 0.05%~100%：新股/异常放量别把历史筹码一把抹平
        t = min(1.0, max(0.0005, t))
        chips = [c * (1.0 - t) for c in chips]
        mid = ((b.get("open") or b["close"]) + b["close"] + hi + lo) / 4.0
        tw = _tri_weights(lo, hi, mid, centers)
        chips = [c + t * w for c, w in zip(chips, tw)]

    total = sum(chips)
    if total <= 0:
        return {"ok": False, "buckets": [], "stats": None, "bars_used": len(used),
                "note": "筹码总量为 0（成交量为空？）"}

    try:
        cur = float(price if price is not None else used[-1]["close"])
    except (TypeError, ValueError):
        cur = float(used[-1]["close"])

    buckets = []
    profit_w = 0.0
    avg_num = 0.0
    for p, w in zip(centers, chips):
        share = w / total
        avg_num += p * share
        is_profit = p <= cur
        if is_profit:
            profit_w += share
        buckets.append({"p": round(p, 3), "w": round(share, 6), "profit": is_profit})

    # 90% 成本区间：从最低价往上累积 5% / 95% 分位
    def _quantile(q):
        acc = 0.0
        for p, w in zip(centers, chips):
            acc += w / total
            if acc >= q:
                return p
        return centers[-1]

    p05, p95 = _quantile(0.05), _quantile(0.95)
    conc = ((p95 - p05) / (p95 + p05) * 100) if (p95 + p05) > 0 else None

    return {
        "ok": True,
        "buckets": buckets,
        "stats": {
            "price": round(cur, 3),
            "avg_cost": round(avg_num, 3),
            "profit_ratio": round(profit_w * 100, 2),      # 获利比例 %
            "locked_ratio": round((1 - profit_w) * 100, 2),  # 套牢比例 %
            "p90_low": round(p05, 3),
            "p90_high": round(p95, 3),
            "concentration": round(conc, 2) if conc is not None else None,
        },
        "bars_used": len(used),
        "note": "三角分布 + 换手衰减估算（流通股本按当前值近似），与东财数值不会逐点相同",
    }
