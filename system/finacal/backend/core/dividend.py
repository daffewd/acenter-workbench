# -*- coding: utf-8 -*-
"""红利 / 蓝筹股筛选（东财选股器 + 本地评分 + 动量补全）。

数据源：`https://data.eastmoney.com/dataapi/xuangu/list` —— 东财「选股器」背后的接口。
🔴 字段名是**拼音缩写**，别按英文猜（踩过）：
     ZXGXL            最新股息率（%）      ← 以为是 DIVIDEND_YIELD_RATIO，被整列丢弃
     PE9              市盈率（动态）
     ROE_WEIGHT       ROE（加权）
     TOTAL_MARKET_CAP 总市值（元）
     FREE_CAP         流通市值（元）
     INDUSTRY / LISTING_DATE / TURNOVERRATE / NEW_PRICE / CHANGE_RATE
    市净率（PB）类字段（PBZN/PB/PBLF/PBNEW…）一律被丢弃，所以这里不提供 PB。
  另外：sty 里只要有一个非法字段，**整批字段全被丢掉**（返回里啥都没有），
  排查时容易误判成"接口挂了"，务必单个字段验证。

为什么用选股器而不是 push2 行情接口：push2 的 clist 里没有股息率，
只能一只只去 F10 查，几百只跑不完；选股器能直接按股息率排序全市场筛。

🔴 高股息 ≠ 便宜：股息率高常常是**股价跌出来的**（分母变小），也可能是一次性
特别分红。所以本地还会用 K 线补「近 20 日涨跌 / 60 日位置」，把「跌出来的高股息」
标成风险，别让模型只看股息率就下结论。
"""
import json
import os
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SEL_URL = 'https://data.eastmoney.com/dataapi/xuangu/list'
FIELDS = ('SECURITY_CODE,SECURITY_NAME_ABBR,NEW_PRICE,CHANGE_RATE,ZXGXL,PE9,'
          'ROE_WEIGHT,TOTAL_MARKET_CAP,INDUSTRY,LISTING_DATE,TURNOVERRATE')
CACHE_TTL = 600.0            # 10 分钟：选股器是实时筛，别把人家当轮询靶子
_CACHE = {}

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 名称里带这些词的一律剔掉：ST/*ST/退市整理，红利策略最忌讳踩这种
_BAD_WORDS = ('ST', '退', '*', 'N ', 'C ')


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={
        'User-Agent': 'Mozilla/5.0 (gongzuotai-finacal)',
        'Referer': 'https://data.eastmoney.com/xuangu/',
    })
    with _OPENER.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))


def _years_listed(listing):
    """上市年限（年，浮点）。解析失败返回 None。"""
    try:
        t = time.strptime(str(listing)[:10], '%Y-%m-%d')
    except (TypeError, ValueError):
        return None
    return (time.time() - time.mktime(t)) / (365.25 * 86400.0)


def score(yld, pe, roe, cap_yi):
    """红利适配度 0~100：股息率 40 + 估值 25 + 质量 25 + 规模 10。

    只是排序用的相对分，不是"买入建议"——真正的判断交给模型 + 用户自己。
    """
    s = 0.0
    if yld:
        s += min(40.0, yld / 6.0 * 40.0)
    if pe and pe > 0:
        if pe < 8:
            s += 25.0
        elif pe < 15:
            s += 25.0 - (pe - 8) / 7.0 * 10.0
        elif pe < 25:
            s += 15.0 - (pe - 15) / 10.0 * 10.0
    if roe:
        s += max(0.0, min(25.0, (roe - 8.0) / 12.0 * 25.0))
    if cap_yi:
        s += max(0.0, min(10.0, (cap_yi - 300.0) / 700.0 * 10.0))
    return round(s, 1)


def _tag(s):
    if s >= 80:
        return '优选'
    if s >= 70:
        return '可关注'
    return '观察'


def fetch(min_yield=3.0, min_cap_yi=300, min_roe=8.0, max_pe=25.0,
          limit=40, use_cache=True):
    """按红利条件筛蓝筹股。返回 {'ok','rows','count','ts','params'}。

    默认口径（可在前端调）：
        股息率 ≥ 3%、总市值 ≥ 300 亿、ROE ≥ 8%、0 < PE < 25
    前三条保证「蓝筹 + 真分红」，PE 上限把明显高估的剔掉。
    """
    key = '%.2f|%.0f|%.1f|%.1f|%d' % (min_yield, min_cap_yi, min_roe, max_pe, limit)
    if use_cache:
        hit = _CACHE.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL:
            return dict(hit[1], cached=True)

    flt = '(ZXGXL>%.2f)(TOTAL_MARKET_CAP>%d)(ROE_WEIGHT>%.2f)(PE9>0)(PE9<%.2f)' % (
        min_yield, int(min_cap_yi * 1e8), min_roe, max_pe)
    params = {
        'st': 'ZXGXL', 'sr': '-1', 'ps': str(limit), 'p': '1',
        'sty': FIELDS, 'filter': flt,
        'source': 'SELECT_SECURITIES', 'client': 'WEB',
    }
    url = SEL_URL + '?' + urllib.parse.urlencode(params)
    try:
        d = _get(url)
    except Exception as e:
        return {'ok': False, 'msg': '东财选股器请求失败：%s' % e, 'rows': []}
    res = d.get('result') or {}
    raw = res.get('data') or []
    if not raw:
        return {'ok': False, 'msg': '东财选股器没有返回数据（可能字段/参数变了）',
                'rows': [], 'count': 0}

    rows = []
    for r in raw:
        name = (r.get('SECURITY_NAME_ABBR') or '').strip()
        code = str(r.get('SECURITY_CODE') or '')
        if not code or not name:
            continue
        if any(w in name for w in _BAD_WORDS):
            continue
        yrs = _years_listed(r.get('LISTING_DATE'))
        if yrs is not None and yrs < 3:          # 上市不满 3 年不谈"长期分红"
            continue
        cap = (r.get('TOTAL_MARKET_CAP') or 0) / 1e8
        yld, pe, roe = r.get('ZXGXL'), r.get('PE9'), r.get('ROE_WEIGHT')
        s = score(yld, pe, roe, cap)
        rows.append({
            'code': code, 'name': name,
            'price': r.get('NEW_PRICE'), 'chg': r.get('CHANGE_RATE'),
            'yield': round(yld, 2) if yld is not None else None,
            'pe': round(pe, 2) if pe is not None else None,
            'roe': round(roe, 2) if roe is not None else None,
            'cap': round(cap, 0),
            'industry': r.get('INDUSTRY') or '',
            'listing': (r.get('LISTING_DATE') or '')[:10],
            'turnover': r.get('TURNOVERRATE'),
            'score': s, 'tag': _tag(s),
            'flags': [],
        })
    rows.sort(key=lambda x: -(x['score'] or 0))
    out = {'ok': True, 'rows': rows, 'count': res.get('count'),
           'ts': time.time(), 'params': {'min_yield': min_yield,
                                         'min_cap_yi': min_cap_yi,
                                         'min_roe': min_roe, 'max_pe': max_pe}}
    _CACHE[key] = (time.time(), out)
    return out


# ── 动量补全：识别「跌出来的高股息」 ─────────────────────────────────────
_MOM = {}
_MOM_TTL = 600.0


def momentum(code):
    """近 20 日涨跌 / 60 日位置（K 线来自 data_service，失败返回空）。"""
    hit = _MOM.get(code)
    if hit and time.time() - hit[0] < _MOM_TTL:
        return hit[1]
    try:
        from core.data_service import get_kline
        bars = [b for b in (get_kline(code, 120) or []) if b.get('close')]
    except Exception:
        bars = []
    closes = [float(b['close']) for b in bars]
    out = {}
    if len(closes) >= 21:
        base = closes[-21]
        if base:
            out['chg20'] = round((closes[-1] / base - 1.0) * 100.0, 2)
        win = closes[-60:]
        hi, lo = max(win), min(win)
        out['pos60'] = round((closes[-1] - lo) / (hi - lo) * 100.0, 0) if hi > lo else None
        if hi:
            out['dd_from_high'] = round((closes[-1] / hi - 1.0) * 100.0, 2)
    _MOM[code] = (time.time(), out)
    return out


def momentum_many(codes, workers=4):
    """并发补动量（单只 1~3s，4 并发够用；别开太高，K 线源会被打限）。"""
    codes = [c for c in codes if c][:24]
    if not codes:
        return {}
    out = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(momentum, c): c for c in codes}
        for fu in futs:
            c = futs[fu]
            try:
                out[c] = fu.result()
            except Exception:
                out[c] = {}
    return out


def annotate(rows, moments):
    """把动量并进行，并打上风险标记（高股息陷阱的直观提示）。"""
    for r in rows:
        m = moments.get(r['code']) or {}
        r.update(m)
        flags = []
        if m.get('chg20') is not None and m['chg20'] <= -8:
            flags.append('近月走弱')
        if m.get('pos60') is not None and m['pos60'] >= 90:
            flags.append('60日高位')
        if r.get('pe') and r['pe'] > 20:
            flags.append('估值偏高')
        r['flags'] = flags
    return rows
