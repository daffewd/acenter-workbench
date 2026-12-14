# -*- coding: utf-8 -*-
"""持仓逐票「AI 简评」的多维上下文：技术面 + 资金面 + 真实交易画像。

为什么另起一份（和 em_trades.analyze_context / llm_helper.analyze_stock 的
800 字长复盘并存）：
  - 概览页「持仓明细」一屏 4~10 行，长复盘塞不进表格，用户也不会逐行读；
    表格里要的是「一句判断 + 一个动作」，但支撑这个判断的输入反而是多维的。
  - 所以这里把三路数据压成一份紧凑上下文，交给**一次**轻量 LLM 调用：

        技术面  ← get_kline(120 日)：MA5/10/20/60、60 日位置分位、距高点回撤、
                  20 日涨跌幅、5/20 日量比、20 日年化波动率
        资金面  ← fetch_sina_moneyflow：主力净额、主力占比
        交易面  ← em_trades.analyze_context：买卖均价/笔数/已实现/现金流口径总盈亏
                  （东财「成本价」是摊薄成本，这里用的是校正后的口径）

  - K 线与资金流向都是外网接口（新浪），10 分钟内复用，别被前端轮询反复打。

⚠️ 拿不到的数据一律显式缺省，绝不编：tech 为空就把「未提供」写进上下文，
提示词里也禁止模型就缺失的维度发表判断。
"""
import math
import time

from core import em_trades
from core.data_service import fetch_sina_moneyflow, get_kline

CACHE_TTL = 600.0          # 技术面/资金面 10 分钟（盘中足够，别打爆新浪）
_CACHE = {}


def _ma(vals, n):
    """简单均线：最后 n 个值的算术平均，数据不足返回 None。"""
    if not vals or n <= 0 or len(vals) < n:
        return None
    return sum(vals[-n:]) / float(n)


def _chg(vals, n):
    """近 n 根涨跌幅（%），数据不足返回 None。"""
    if not vals or len(vals) <= n:
        return None
    base = vals[-1 - n]
    if not base:
        return None
    return (vals[-1] / base - 1.0) * 100.0


def _r(v, nd=2):
    return None if v is None else round(v, nd)


def tech(code, days=120):
    """技术面快照。取不到 K 线返回空 dict（调用方据此标注「未提供」）。"""
    bars = get_kline(code, days) or []
    bars = [b for b in bars if b.get('close')]
    if len(bars) < 20:
        return {}
    closes = [float(b['close']) for b in bars]
    highs = [float(b.get('high') or b['close']) for b in bars]
    lows = [float(b.get('low') or b['close']) for b in bars]
    vols = [float(b.get('volume') or 0) for b in bars]
    last = closes[-1]

    win = min(60, len(closes))
    hi, lo = max(highs[-win:]), min(lows[-win:])
    pos = (last - lo) / (hi - lo) * 100.0 if hi > lo else None

    # 日收益年化波动率（252 交易日）
    rets = [(closes[i] / closes[i - 1] - 1.0)
            for i in range(1, len(closes)) if closes[i - 1]]
    vol_ann = None
    if len(rets) >= 10:
        m = sum(rets) / len(rets)
        var = sum((x - m) ** 2 for x in rets) / (len(rets) - 1)
        vol_ann = math.sqrt(var) * math.sqrt(252) * 100.0

    ma20 = _ma(closes, 20)
    v5, v20 = _ma(vols, 5), _ma(vols, 20)
    return {
        'last': _r(last, 3),
        'ma5': _r(_ma(closes, 5), 3),
        'ma10': _r(_ma(closes, 10), 3),
        'ma20': _r(ma20, 3),
        'ma60': _r(_ma(closes, 60), 3),
        'ma20_gap': _r((last / ma20 - 1.0) * 100.0) if ma20 else None,
        'chg5': _r(_chg(closes, 5)),
        'chg20': _r(_chg(closes, 20)),
        'pos60': _r(pos, 0),
        'high60': _r(hi, 3),
        'low60': _r(lo, 3),
        'dd_from_high': _r((last / hi - 1.0) * 100.0) if hi else None,
        'vol_ratio': _r(v5 / v20, 2) if v20 else None,
        'vol_ann': _r(vol_ann, 1),
        'bars': len(bars),
        'end_date': bars[-1].get('date', ''),
    }


def moneyflow(code):
    """资金面快照（新浪主力资金）。接口常抽风，取不到返回 {}。"""
    d = fetch_sina_moneyflow(code) or {}
    if not d:
        return {}
    out = {}
    for k in ('netamount', 'r0x_ratio', 'r0_in', 'r0_out'):
        if d.get(k) is not None:
            try:
                out[k] = round(float(d[k]), 2)
            except (TypeError, ValueError):
                pass
    return out


def snapshot(code, use_cache=True):
    """技术面 + 资金面（10 分钟缓存）。"""
    now = time.time()
    hit = _CACHE.get(code)
    if use_cache and hit and now - hit[0] < CACHE_TTL:
        return hit[1]
    snap = {'tech': tech(code), 'flow': moneyflow(code), 'snap_at': now}
    _CACHE[code] = (now, snap)
    return snap


def build_ctx(code, use_cache=True):
    """合成简评上下文：交易画像（含筹码口径校正）+ 技术面 + 资金面。"""
    ctx = em_trades.analyze_context(code) if use_cache else em_trades.fetch(code)
    if not ctx.get('ok'):
        return ctx
    snap = snapshot(code, use_cache=use_cache)
    ctx['tech'] = snap['tech']
    ctx['flow'] = snap['flow']
    # 技术面缺失要说明白，别让模型「凭感觉」谈形态
    ctx['tech_missing'] = not bool(snap['tech'])
    return ctx
