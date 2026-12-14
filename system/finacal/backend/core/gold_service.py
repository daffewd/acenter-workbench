# -*- coding: utf-8 -*-
"""贵金属行情聚合服务（2026-11-20 由「黄金看板」扩成「贵金属」）。

按金属（金 / 银 / 铂 / 钯）分组，每组给四类数据：
  1. 国际现货 —— 新浪 hf_XAU(伦敦金) / hf_XAG(伦敦银) / hf_XPT(纽约铂金) / hf_XPD(纽约钯金)
  2. 国际期货 —— 新浪 hf_GC(纽约黄金) / hf_SI(纽约白银)，美元/盎司
  3. 国内期货 —— 新浪 nf_AU0(沪金连续) / nf_AG0 / nf_PT0 / nf_PD0
  4. 国内现货 —— 京东积存金 Au9999（元/克，仅黄金有）
另附该金属的 A 股 ETF / 关联股票（新浪批量行情）。

外部请求一律复用 core.data_service 的 session / 限流 / 缓存，和现有行情链路一致。
顶层仍保留 comex / jd_gold / gold_etfs / related_stocks 四个旧字段：
card.py 的「黄金」小卡直接读 comex 里的 hf_GC，别让它因为改结构而挂掉。
"""

import json
import re
import time

import core.data_service as ds


# ── 标的池 ────────────────────────────────────────────────────────────────────
# 国际现货（美元/盎司）—— XAU/XAG 是伦敦现货，XPT/XPD 是纽约铂钯
_INTL_SPOT = {
    "hf_XAU": ("伦敦金（现货）", "美元/盎司"),
    "hf_XAG": ("伦敦银（现货）", "美元/盎司"),
    "hf_XPT": ("国际铂金", "美元/盎司"),
    "hf_XPD": ("国际钯金", "美元/盎司"),
}

# 国际期货（COMEX / NYMEX，美元/盎司）
_INTL_FUT = {
    "hf_GC": ("纽约黄金（COMEX）", "美元/盎司"),
    "hf_SI": ("纽约白银（COMEX）", "美元/盎司"),
}

# 国内期货连续（上期所 / 上金所口径）
_CN_FUT = {
    "nf_AU0": ("沪金连续", "元/克"),
    "nf_AG0": ("沪银连续", "元/千克"),
    "nf_PT0": ("铂连续", "元/克"),
    "nf_PD0": ("钯连续", "元/克"),
}

# 每种金属：国际现货 / 国际期货 / 国内期货 / ETF / 关联股票
_METALS = [
    {
        "key": "gold", "label": "黄金", "icon": "🥇",
        "intl_spot": "hf_XAU", "intl_fut": "hf_GC", "cn_fut": "nf_AU0", "cn_spot": "jd",
        "etfs": ["518880", "159934", "159937", "518800", "518850"],
        "stocks": [
            ("601899", "紫金矿业"), ("600547", "山东黄金"), ("600489", "中金黄金"),
            ("002155", "湖南黄金"), ("600988", "赤峰黄金"), ("000975", "山金国际"),
        ],
    },
    {
        "key": "silver", "label": "白银", "icon": "🥈",
        "intl_spot": "hf_XAG", "intl_fut": "hf_SI", "cn_fut": "nf_AG0", "cn_spot": None,
        "etfs": ["161226"],                      # 国投瑞银白银期货(LOF)，A 股唯一白银品种
        "stocks": [
            ("000603", "盛达资源"), ("000426", "兴业银锡"), ("002716", "金贵银业"),
            ("600961", "株冶集团"), ("600531", "豫光金铅"),
        ],
    },
    {
        "key": "platinum", "label": "铂金", "icon": "⚪",
        "intl_spot": "hf_XPT", "intl_fut": None, "cn_fut": "nf_PT0", "cn_spot": None,
        "etfs": [],
        "stocks": [("600459", "贵研铂业")],
    },
    {
        "key": "palladium", "label": "钯金", "icon": "⚫",
        "intl_spot": "hf_XPD", "intl_fut": None, "cn_fut": "nf_PD0", "cn_spot": None,
        "etfs": [],
        # A股没有纯钯标的，硬挂贵研铂业（只有回收业务沾边）会被当成编数据 -> 留空显示「暂无」
        "stocks": [],
    },
]

# 京东 quotegate 网关：返回 Au9999 实时报价序列 + 点差序列，无需登录
_JD_GOLD_URL = "https://ms.jr.jd.com/gw2/generic/quotegate/h5/m/getGoldQuoteAndSpreads"
_JD_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Origin": "https://btfront.jd.com",
    "Referer": "https://btfront.jd.com/release/goldpc/?app=1&version=1.0.29",
    "Content-Type": "application/json",
}

_CACHE_TTL = 20          # 新鲜期 20s：看板轮询频率内复用，避免频繁打外部接口
_CACHE_STALE = 300       # 过期兜底 5min：接口抖动时返回旧数据


def _fetch_jd_gold():
    """拉取京东积存金实时报价。

    Returns:
        dict | None: {price, day_open, change, change_pct, spread, ts, unit, series}
        series 为日内 Au9999 分时序列 [{t, price}]，供前端 sparkline 使用。
    """
    if ds.requests is None:
        return None
    try:
        r = ds.requests.post(_JD_GOLD_URL, json={}, headers=_JD_HEADERS, timeout=8)
        data = r.json().get("resultData", {}).get("data", {})
    except Exception as e:
        print(f"[gold] jd quotegate failed: {e}")
        return None

    au = data.get("au9999QuoteList") or []
    spread = data.get("spreadList") or []
    if not au:
        return None

    # au 元素形如 ["2026-08-10 13:15", "941.00"]
    series = []
    for item in au:
        try:
            series.append({"t": item[0], "price": float(item[1])})
        except (IndexError, ValueError, TypeError):
            continue
    if not series:
        return None

    price = series[-1]["price"]
    day_open = series[0]["price"]
    change = round(price - day_open, 2)
    change_pct = round(change / day_open * 100, 3) if day_open else 0.0
    # 最新点差
    cur_spread = None
    if spread:
        try:
            cur_spread = float(spread[-1][1])
        except (IndexError, ValueError, TypeError):
            cur_spread = None

    return {
        "price": price,
        "day_open": day_open,
        "change": change,
        "change_pct": change_pct,
        "spread": cur_spread,
        "ts": series[-1]["t"],
        "unit": "元/克",
        "series": series,
    }


def _sina_to_quote(q, fallback_name="", unit=""):
    """把 fetch_sina_quotes / _fetch_sina_misc 的标准行情字典规整为看板条目。"""
    if not q or not q.get("price"):
        return None
    return {
        "symbol": q.get("symbol", ""),
        "name": q.get("name") or fallback_name,
        "price": q["price"],
        "prev_close": q.get("prev_close") or q["price"],
        "change_pct": q.get("change_pct") or 0.0,
        "open": q.get("open"),
        "high": q.get("high"),
        "low": q.get("low"),
        "volume": q.get("volume") or 0,
        "unit": unit,
    }


def _fetch_intl(symbols):
    """国际盘（hf_ 前缀）：返回 {symbol: quote}。"""
    if not symbols:
        return {}
    rows = ds._fetch_sina_misc(list(symbols)) or []
    return {r.get("symbol"): r for r in rows}


def _fetch_sina_nf(symbols):
    """国内期货连续（nf_ 前缀）。

    新浪 nf_ 的字段和 hf_ 完全不同，data_service._fetch_sina_misc 只认 gb_/hf_，
    所以这里单独解析。实测字段：
      0 名称 1 时间HHMMSS 2 开 3 高 4 低 5 (0) 6 买价 7 卖价 8 最新
      9 (0) 10 昨结算 11..12 买卖量 13 持仓 14 成交 15 交易所 16 品种 17 日期

    Returns:
        dict: {symbol: quote}，取不到的品种直接不出现。
    """
    if ds.requests is None or not symbols:
        return {}
    url = "https://hq.sinajs.cn/list=" + ",".join(symbols)
    headers = {"Referer": "https://finance.sina.com.cn",
               "User-Agent": "Mozilla/5.0 (finacal)"}
    r = ds._rate_limited_get(url, headers=headers, timeout=10, source="sina-nf")
    if r is None:
        print("[gold] sina nf failed")
        return {}
    text = r.content.decode("gbk", errors="ignore")

    out = {}
    for line in text.split("\n"):
        m = re.match(r'var hq_str_(nf_\w+)="([^"]*)"', line.strip())
        if not m:
            continue
        code, payload = m.groups()
        parts = payload.split(",")
        if len(parts) < 11:
            continue
        try:
            last = float(parts[8] or 0)
            prev = float(parts[10] or 0) or float(parts[5] or 0) or last
            if last <= 0:
                continue
            out[code] = {
                "symbol": code,
                "name": parts[0] or code,
                "price": last,
                "prev_close": prev,
                "change_pct": round((last - prev) / prev * 100, 3) if prev else 0.0,
                "open": float(parts[2] or 0),
                "high": float(parts[3] or 0),
                "low": float(parts[4] or 0),
                "volume": float(parts[14] or 0) if len(parts) > 14 else 0,
                "time": parts[1] or "",
                "date": parts[17] if len(parts) > 17 else "",
                "unit": _CN_FUT.get(code, ("", "元"))[1],
            }
        except (ValueError, TypeError, IndexError):
            continue
    return out


def _fetch_sina_gds(symbols):
    """上金所现货实时报价（新浪 gds_ 前缀，gbk）。

    实测 gds_AU9999 = "755.01,0,755.01,765.98,773.50,755.01,02:30:00,764.55,770.50,8998,16.00,2.00,2026-11-21,沪金99"
      0 最新 · 2 买价 · 3 开 · 4 高 · 5 低 · 6 时间 · 7 昨收 · 8 昨结 · 9 成交量 · 12 日期 · 13 名称

    开/高/低这三位的顺序在 gds_ 上没有官方文档，只靠一天数据推不准，所以**只往外报
    最新价 + 昨收 + 时间**（这两个能和上金所日K 的收盘交叉验证），其余留空，不编。

    Returns:
        dict: {symbol: quote}，取不到的品种直接不出现。
    """
    if ds.requests is None or not symbols:
        return {}
    url = "https://hq.sinajs.cn/list=" + ",".join(symbols)
    headers = {"Referer": "https://finance.sina.com.cn",
               "User-Agent": "Mozilla/5.0 (finacal)"}
    r = ds._rate_limited_get(url, headers=headers, timeout=10, source="sina-gds")
    if r is None:
        print("[gold] sina gds failed")
        return {}
    text = r.content.decode("gbk", errors="ignore")

    out = {}
    for line in text.split("\n"):
        m = re.match(r'var hq_str_(gds_\w+)="([^"]*)"', line.strip())
        if not m:
            continue
        code, payload = m.groups()
        parts = payload.split(",")
        if len(parts) < 13:
            continue
        try:
            last = float(parts[0] or 0)
            prev = float(parts[7] or 0)
            if last <= 0:
                continue
            out[code] = {
                "symbol": code,
                "name": parts[13] if len(parts) > 13 else code,
                "price": last,
                "prev_close": prev or last,
                "change_pct": round((last - prev) / prev * 100, 3) if prev else 0.0,
                "open": None, "high": None, "low": None,
                "volume": float(parts[9] or 0) if len(parts) > 9 else 0,
                "time": parts[6] or "",
                "date": parts[12] if len(parts) > 12 else "",
                "unit": "元/克",
            }
        except (ValueError, TypeError, IndexError):
            continue
    return out


def _fetch_a_share(symbols, name_map=None):
    """A 股 ETF / 股票批量行情（新浪 hq.sinajs.cn）。"""
    if not symbols:
        return []
    quote_map = ds.fetch_sina_quotes(symbols) or {}
    name_map = name_map or {}
    out = []
    for sym in symbols:
        q = quote_map.get(sym)
        item = _sina_to_quote(q, fallback_name=name_map.get(sym, ""), unit="元")
        if item:
            if not item["name"]:
                item["name"] = name_map.get(sym, "")
            out.append(item)
    return out


# ── 分时 / 日 K（新浪期货 JSONP）──────────────────────────────────────────────
# 卡片 symbol(hf_/nf_) → 曲线 symbol。实测 2026-11-21 六个国际品种 + 四个国内连续全有数据。
#   国际：XAU / XAG / XPT / XPD / GC / SI    国内：AU0 / AG0 / PT0 / PD0
# 京东积存金(Au9999) 的日K 走上金所官网（见 sge_daily），分时仍走 quotegate。
_CURVE_MAP = {
    "hf_XAU": ("intl", "XAU"), "hf_XAG": ("intl", "XAG"),
    "hf_XPT": ("intl", "XPT"), "hf_XPD": ("intl", "XPD"),
    "hf_GC": ("intl", "GC"), "hf_SI": ("intl", "SI"),
    "nf_AU0": ("cn", "AU0"), "nf_AG0": ("cn", "AG0"),
    "nf_PT0": ("cn", "PT0"), "nf_PD0": ("cn", "PD0"),
    # 银行积存金 = 上金所 Au99.99 的报价基准（民生/招行/工行都按它加点差报）
    "Au9999": ("sge", "Au99.99"),
    "Au99.99": ("sge", "Au99.99"),
    "Au99.95": ("sge", "Au99.95"),
    "Au100g": ("sge", "Au100g"),
    "AUTD": ("sge", "Au(T+D)"),
    # 各家银行自己的积存金报价（不是 Au99.99 换算），日K 走日金价聚合接口，见 bank_jcj_daily
    "icbc-jcj": ("bank", "icbc-jcj"), "cmbc-jcj": ("bank", "cmbc-jcj"),
    "czb-jcj": ("bank", "czb-jcj"), "cib-jcj": ("bank", "cib-jcj"),
    "cncb-jcj": ("bank", "cncb-jcj"), "cgb-jcj": ("bank", "cgb-jcj"),
    # 金银比：后端用伦敦金/伦敦银日收盘算出来的序列，不对应任何行情代码
    "RATIO": ("ratio", "RATIO"),
}
_CURVE_TTL = 30
_CURVE_STALE = 180
_SINA_FUT = "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_=/"

# 上金所官网日K（公开接口，2016-12 至今）。返回 {"time": [[日期, 开, 收, 低, 高], ...]}
_SGE_KLINE_URL = "https://www.sge.com.cn/graph/Dailyhq?instid="
_SGE_HEADERS = {
    "Referer": "https://www.sge.com.cn/sjzx/mrhq",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
}
_SGE_TTL = 300        # 日线一天才动一次，5 分钟缓存足够
_SGE_STALE = 3600


# ── 银行积存金（日金价 rijinjia.com 聚合）─────────────────────────────────────
# 2026-11-21 接入。这几家（工行/民生/浙商/兴业/中信/广发）的积存金是**各家自己的买卖报价**，
# 不是 Au99.99 换算出来的：同一时刻实测工行 767.05 / 民生 759.85 / 浙商 756.03，
# 而 Au99.99 只有 755.01 —— 之前拿基准价顶成各家报价被老大判过「数据不对」，绝不再犯。
#
# 数据来源两条：
#   1. 列表页 https://www.rijinjia.com/jicunjin 服务端渲染，每 1~2 分钟刷新（上一次解析已是 2 分钟前）
#   2. 历史  https://www.rijinjia.com/index.php?jinjia_api-chart_history&symbol=<alias>&format=ohlc
#      实测该站只存了 10 个交易日的日线（2026-11-12 起），传 days 多大都一样，别指望长历史。
_BANK_JCJ = [
    ("icbc-jcj", "工行积存金"),
    ("cmbc-jcj", "民生积存金"),
    ("czb-jcj", "浙商积存金"),
    ("cib-jcj", "兴业积存金"),
    ("cncb-jcj", "中信积存金"),
    ("cgb-jcj", "广发积存金"),
]
_RJJ_LIST = "https://www.rijinjia.com/jicunjin"
_RJJ_HIST = ("https://www.rijinjia.com/index.php?jinjia_api-chart_history"
             "&days=365&symbol=%s&format=ohlc")
_RJJ_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/140.0 Safari/537.36",
    "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
}
_JCJ_TTL = 60         # 页面自报 1~2 分钟一跳，60s 缓存够新
_JCJ_STALE = 900


def _sina_fut_json(url):
    """拉新浪期货 JSONP 并剥壳：`/*...*/ var _=({...});` → dict / list。

    Returns:
        dict | list | None: 解析失败一律 None（上层当「暂无曲线」处理，不编）。
    """
    if ds.requests is None:
        return None
    headers = {"Referer": "https://finance.sina.com.cn",
               "User-Agent": "Mozilla/5.0 (finacal)"}
    r = ds._rate_limited_get(url, headers=headers, timeout=10, source="sina-fut")
    if r is None:
        return None
    text = r.text or ""
    # 前缀固定是 /*<script>location.href='//sina.com';</script>*/ —— 里面的 = 会骗到 find("=")，
    # 所以先认 `var _=`，找不到再退回最后一个 "="（2026-11-21 实测踩过）
    key = "var _="
    i = text.rfind(key)
    if i >= 0:
        body = text[i + len(key):]
    else:
        i = text.rfind("=")
        if i < 0:
            return None
        body = text[i + 1:]
    body = body.strip().rstrip(";").strip()
    if body.startswith("(") and body.endswith(")"):
        body = body[1:-1]
    try:
        return json.loads(body)
    except Exception as e:
        print(f"[gold] futures jsonp parse failed: {e}")
        return None


def _intl_minline(sym):
    """国际盘分时 → [[HH:MM, price], ...]。

    首行格式特殊（[日期, 开, 交易所, "", "07:00", ...]），时间取第 4 位，读不到就丢掉这一行。
    """
    obj = _sina_fut_json(_SINA_FUT + f"GlobalFuturesService.getGlobalFuturesMinLine?symbol={sym}")
    rows = (obj or {}).get("minLine_1d") or []
    pts = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 2:
            continue
        t = str(row[0])
        if len(t) > 5:                       # 首行 time 位放的是日期
            t = str(row[4]) if len(row) > 4 else ""
            if not t:
                continue
        try:
            p = float(row[1])
        except (TypeError, ValueError):
            continue
        if p > 0:
            pts.append([t, p])
    return pts


def _cn_minline(sym):
    """国内期货分时（1 分钟）→ [[HH:MM, close], ...]。"""
    obj = _sina_fut_json(_SINA_FUT + f"InnerFuturesNewService.getFewMinLine?symbol={sym}&type=1")
    rows = obj if isinstance(obj, list) else []
    pts = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        t = str(row.get("d") or "")
        try:
            p = float(row.get("c") or 0)
        except (TypeError, ValueError):
            continue
        if p > 0:
            pts.append([t[-8:-3] if len(t) > 8 else t, p])
    return pts


def _ratio_minline():
    """金银比（伦敦金 ÷ 伦敦银）分时：两条国际现货曲线按时间戳对齐取交集。

    两边都是 07:00 起的一分钟一个点，正常能对齐；个别分钟只有一侧有数据就跳过。
    """
    g = _intl_minline("XAU")
    s = {t: p for t, p in _intl_minline("XAG")}
    pts = []
    for t, p in g:
        q = s.get(t)
        if q:
            pts.append([t, round(p / q, 3)])
    return pts


def _intl_daily(sym, days):
    obj = _sina_fut_json(_SINA_FUT + f"GlobalFuturesService.getGlobalFuturesDailyKLine?symbol={sym}")
    rows = obj if isinstance(obj, list) else []
    out = []
    for r in rows[-days:]:
        try:
            out.append({"date": str(r["date"]), "open": float(r["open"]),
                        "close": float(r["close"]), "high": float(r["high"]),
                        "low": float(r["low"]), "volume": float(r.get("volume") or 0)})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _cn_daily(sym, days):
    obj = _sina_fut_json(_SINA_FUT + f"InnerFuturesNewService.getDailyKLine?symbol={sym}")
    rows = obj if isinstance(obj, list) else []
    out = []
    for r in rows[-days:]:
        try:
            out.append({"date": str(r["d"]), "open": float(r["o"]),
                        "close": float(r["c"]), "high": float(r["h"]),
                        "low": float(r["l"]), "volume": float(r.get("v") or 0)})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _ratio_daily(days=250):
    """金银比日K = 伦敦金收盘 ÷ 伦敦银收盘（按日期对齐取交集）。

    比值不是原生行情，只有「日收盘」这一个可靠口径，所以：
      收盘 = 当日比值；开盘 = 前一交易日的比值（首根退化成收盘）；
      最高/最低 = max/min(开, 收) —— 不去编造盘中新高/新低。
    volume 恒 0（比值没有成交量概念，前端 hasVol 会自动收掉副图）。

    Returns:
        list[dict]: [{date, open, close, high, low, volume}]
    """
    need = max(30, int(days or 250)) + 5
    g = _intl_daily("XAU", need)
    s = {b["date"]: b for b in _intl_daily("XAG", need)}
    out = []
    prev = None
    for b in g:
        sb = s.get(b["date"])
        if not sb:
            continue
        try:
            r = float(b["close"]) / float(sb["close"])
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        if r <= 0:
            continue
        o = prev if prev else r
        out.append({"date": b["date"], "open": round(o, 3), "close": round(r, 3),
                    "high": round(max(o, r), 3), "low": round(min(o, r), 3), "volume": 0})
        prev = r
    return out[-days:]


def sge_daily(sym="Au99.99", days=250):
    """上金所现货日K（官网公开接口，2016-12 至今）。

    国内所有银行积存金（民生 / 招行 / 工行 / 京东）的报价都以上金所 Au99.99 为基准
    加点差，所以这张图就是它们共同的 K 线骨架。接口没有成交量字段 → volume 一律 0，
    前端 hasVol 会自动把成交量副图收起来，不会留一条空轴。

    Args:
        sym (str): 合约名，Au99.99 / Au99.95 / Au100g / Au(T+D) / Ag(T+D)。
        days (int): 保留最近多少根。

    Returns:
        list[dict]: [{date, open, close, high, low, volume}]；失败返回 []（不编）。
    """
    from urllib.parse import quote
    days = max(5, min(int(days or 250), 1000))
    ck = f"pm_sge_daily_{sym}_{days}"
    cached, is_stale = ds.cache_get(ck, ttl=_SGE_TTL, stale_ttl=_SGE_STALE)
    if not is_stale and cached:
        return cached
    if ds.requests is None:
        return cached or []
    rows = []
    try:
        r = ds.requests.get(_SGE_KLINE_URL + quote(sym, safe=""),
                            headers=_SGE_HEADERS, timeout=12)
        rows = (r.json() or {}).get("time") or []
    except Exception as e:
        print(f"[gold] sge daily {sym} failed: {e}")
        rows = []
    out = []
    # 行格式实测：["2026-11-20", 803.9, 764.55, 755.0, 803.99] = 日期/开/收/低/高
    for row in rows[-days:]:
        try:
            out.append({"date": str(row[0]), "open": float(row[1]),
                        "close": float(row[2]), "low": float(row[3]),
                        "high": float(row[4]), "volume": 0})
        except (IndexError, TypeError, ValueError):
            continue
    if out:
        ds.cache_set(ck, out)
        return out
    return cached or []


def _parse_bank_jcj(html):
    """从日金价列表页抠出各家积存金报价。

    页面是服务端渲染的表格，每行形如：
        <a href=".../jicunjin/icbc-jcj.html" ...>工商银行积存金</a> ... </tr>
        单元格上挂着 data-pa="icbc-jcj"（价格）/ data-pa-cv（涨跌额）/ data-pa-cp（涨跌幅）

    昨收用「价格 - 涨跌额」反推，比再抠一个没有标记的「昨日收盘」单元格稳（实测两者一致）。
    任何一家解析不出来就跳过该家，不补 0、不猜。
    """
    out = []
    if not html:
        return out
    for alias, label in _BANK_JCJ:
        a = re.escape(alias)
        mp = re.search(r'data-pa="%s"[^>]*>\s*([\d.]+)' % a, html)
        if not mp:
            continue
        try:
            price = float(mp.group(1))
        except ValueError:
            continue
        if price <= 0:
            continue
        cv = None
        mc = re.search(r'data-pa-cv="%s"[^>]*>\s*([+\-]?[\d.]+)' % a, html)
        if mc:
            try:
                cv = float(mc.group(1))
            except ValueError:
                cv = None
        # 涨跌幅单元格里还套了一层 span，单独再取一次数字
        pct = None
        mq = re.search(r'data-pa-cp="%s"[^>]*>(.*?)</td>' % a, html, re.S)
        if mq:
            mn = re.search(r'([+\-]?[\d.]+)\s*%', mq.group(1))
            if mn:
                try:
                    pct = float(mn.group(1))
                except ValueError:
                    pct = None
        prev = round(price - cv, 2) if cv is not None else None
        if pct is None and prev:
            pct = round((price - prev) / prev * 100, 3)
        # 更新时间是「2分钟前」这种相对文本，原样带给前端，别自己编成绝对时间
        tstr = ""
        mt = re.search(r'data-pa-tm="%s"[^>]*>(.*?)</td>' % a, html, re.S)
        if mt:
            tstr = re.sub(r"<[^>]+>", "", mt.group(1)).strip()
        out.append({
            "symbol": alias, "name": label,
            "price": price, "prev_close": prev,
            "change_pct": pct, "open": None, "high": None, "low": None,
            "unit": "元/克", "time": tstr, "basis": False,
            "src": "rijinjia",
        })
    return out


def bank_jcj_spots():
    """六家银行积存金的当前报价（各家自有买卖价，非 Au99.99 换算）。

    Returns:
        list[dict]: [{symbol, name, price, prev_close, change_pct, unit, time, src}]
                    接口挂掉时返回上一次缓存，完全没有就返回 []（前端不出卡，不造假）。
    """
    ck = "pm_bank_jcj_spot"
    cached, is_stale = ds.cache_get(ck, ttl=_JCJ_TTL, stale_ttl=_JCJ_STALE)
    if not is_stale and cached:
        return cached
    if ds.requests is None:
        return cached or []
    rows = []
    try:
        r = ds.requests.get(_RJJ_LIST, headers=_RJJ_HEADERS, timeout=12)
        rows = _parse_bank_jcj(r.text or "")
    except Exception as e:
        print(f"[gold] bank jcj list failed: {e}")
        rows = []
    if rows:
        ds.cache_set(ck, rows)
        return rows
    return cached or []


def bank_jcj_daily(alias, days=250):
    """单家银行积存金日K（日金价聚合接口，format=ohlc）。

    ohlc 每行实测是 [开, 收, 低, 高]（民生 2026-11-12 → [860.52, 832.91, 829.07, 861.5]，
    收 832.91 与同日 prices 对得上），不是常见的 [开,高,低,收] —— 顺序错了图会歪。

    Returns:
        list[dict]: [{date, open, close, high, low, volume}]；没有 ohlc 就返回 []，
        绝不拿收盘价硬凑成 开=高=低=收（那是编数据）。
    """
    days = max(5, min(int(days or 250), 1000))
    ck = f"pm_bank_jcj_daily_{alias}_{days}"
    cached, is_stale = ds.cache_get(ck, ttl=_SGE_TTL, stale_ttl=_SGE_STALE)
    if not is_stale and cached:
        return cached
    if ds.requests is None:
        return cached or []
    out = []
    try:
        r = ds.requests.get(_RJJ_HIST % alias, headers=_RJJ_HEADERS, timeout=12)
        data = ((r.json() or {}).get("data") or {})
        dates = data.get("dates") or []
        ohlc = data.get("ohlc") or []
        for d, row in zip(dates, ohlc):
            try:
                out.append({"date": str(d), "open": float(row[0]), "close": float(row[1]),
                            "low": float(row[2]), "high": float(row[3]), "volume": 0})
            except (IndexError, TypeError, ValueError):
                continue
    except Exception as e:
        print(f"[gold] bank jcj daily {alias} failed: {e}")
        out = []
    if out:
        ds.cache_set(ck, out[-days:])
        return out[-days:]
    return cached or []


def get_kline(code, days=90):
    """贵金属日 K（给 /api/kline 分流用）。code 是卡片 symbol，如 hf_XAU / nf_AU0。

    Returns:
        list[dict]: [{date, open, close, high, low, volume}]；不认识的 code 返回 []。
    """
    code = str(code or "").strip()
    m = _CURVE_MAP.get(code)
    if not m:
        # 期货 tab 里的任意 nf_ 连续合约（沪铜 / 螺纹 / 豆粕 / 沪深300股指…）不逐个进
        # _CURVE_MAP —— 那是贵金属卡片专用的映射表。这里统一兜到新浪国内期货日K，
        # 不然点期货行进来会是空图。
        if code.startswith("nf_"):
            m = ("cn", code[3:])
        else:
            return []
    kind, sym = m
    days = max(5, min(int(days or 90), 1000))
    ck = f"pm_kline_{kind}_{sym}_{days}"
    cached, is_stale = ds.cache_get(ck, ttl=_CURVE_TTL, stale_ttl=_CURVE_STALE)
    if not is_stale and cached:
        return cached
    if kind == "sge":
        bars = sge_daily(sym, days)
    elif kind == "ratio":
        bars = _ratio_daily(days)
    elif kind == "bank":
        bars = bank_jcj_daily(sym, days)
    else:
        bars = (_intl_daily if kind == "intl" else _cn_daily)(sym, days)
    if bars:
        ds.cache_set(ck, bars)
        return bars
    return cached or []


def get_spark(codes, limit=240):
    """批量取分时曲线，给卡片底部的迷你线用。

    Args:
        codes (list[str]): 卡片 symbol 列表（hf_/nf_）。
        limit (int): 每码最多保留多少个点（尾部截取，越界不报错）。

    Returns:
        dict[str, dict]: {code: {"points": [[HH:MM, price], ...], "src": "sina"}}
                         取不到的码不出现（前端就不画线，不编数据）。
    """
    out = {}
    if not codes:
        return out
    for code in codes:
        code = str(code or "").strip()
        # 金银比是算出来的序列，不对应任何行情代码，单独一条分支
        if code == "RATIO":
            ck = "pm_spark_ratio"
            cached, is_stale = ds.cache_get(ck, ttl=_CURVE_TTL, stale_ttl=_CURVE_STALE)
            if not is_stale and cached:
                out[code] = cached
                continue
            pts = _ratio_minline()
            if pts:
                item = {"points": pts[-limit:], "src": "sina-futures"}
                ds.cache_set(ck, item)
                out[code] = item
            elif cached:
                out[code] = cached
            continue
        m = _CURVE_MAP.get(code)
        if not m:
            continue
        kind, sym = m
        ck = f"pm_spark_{kind}_{sym}"
        cached, is_stale = ds.cache_get(ck, ttl=_CURVE_TTL, stale_ttl=_CURVE_STALE)
        if not is_stale and cached:
            out[code] = cached
            continue
        if kind == "bank":
            # 银行积存金没有公开分时，迷你线用日线收盘（该站只存了 ~10 个交易日），横轴是日期
            pts = [[b["date"], b["close"]] for b in bank_jcj_daily(sym, 30)]
        else:
            pts = (_intl_minline if kind == "intl" else _cn_minline)(sym)
        if pts:
            item = {"points": pts[-limit:], "src": "sina-futures"}
            ds.cache_set(ck, item)
            out[code] = item
        elif cached:
            out[code] = cached
    return out


def get_jd_intraday(limit=1500):
    """京东积存金(Au9999) 分时 → 详情页分时图要的 OHLC 形状。

    京东只给逐分钟的成交价（没有开高低、没有成交量），所以 O=H=L=C=当分钟价格、volume=0；
    折线画出来和真实分时一致，成交量副图由前端按 hasVol 自动隐藏。

    数据跨两个交易日（实测 1374 点 / 约 22 小时），够画一张 2 日分时。

    Returns:
        list[dict]: [{date: "2026-11-21 05:57", open, close, high, low, volume}]
    """
    ck = "pm_jd_intraday"
    cached, is_stale = ds.cache_get(ck, ttl=_CURVE_TTL, stale_ttl=_CURVE_STALE)
    if not is_stale and cached:
        return cached
    jd = _fetch_jd_gold()
    bars = []
    for p in ((jd or {}).get("series") or [])[-limit:]:
        v = p.get("price")
        if v is None:
            continue
        bars.append({"date": str(p.get("t") or ""), "open": v, "close": v,
                     "high": v, "low": v, "volume": 0})
    if bars:
        ds.cache_set(ck, bars)
        return bars
    return cached or []


def _pack_quote(q, name, unit):
    """把新浪裸行情包成前端卡片要的形状（缺字段就 None，不编）。"""
    if not q:
        return None
    return {
        "symbol": q.get("symbol", ""),
        "name": name or q.get("name") or "",
        "price": q.get("price"),
        "prev_close": q.get("prev_close"),
        "change_pct": q.get("change_pct") or 0.0,
        "open": q.get("open"),
        "high": q.get("high"),
        "low": q.get("low"),
        "time": q.get("time") or q.get("date") or "",
        "unit": unit,
    }


def fetch_gold_dashboard():
    """贵金属看板：按金属分组（金 / 银 / 铂 / 钯），20s 缓存，抖动时最多回 5min 旧数据。"""
    key = "gold_dashboard"
    cached, is_stale = ds.cache_get(key, ttl=_CACHE_TTL, stale_ttl=_CACHE_STALE)
    if not is_stale and cached is not None:
        return cached
    stale_data = cached

    jd_gold = _fetch_jd_gold()

    intl_all = _fetch_intl(list(_INTL_SPOT) + list(_INTL_FUT))
    cn_all = _fetch_sina_nf(list(_CN_FUT))
    sge_spot = (_fetch_sina_gds(["gds_AU9999"]) or {}).get("gds_AU9999")

    metals = []
    for cfg in _METALS:
        spot_sym = cfg.get("intl_spot")
        fut_sym = cfg.get("intl_fut")
        cn_sym = cfg.get("cn_fut")

        spot = _pack_quote(intl_all.get(spot_sym), _INTL_SPOT.get(spot_sym, ("", ""))[0],
                           _INTL_SPOT.get(spot_sym, ("", ""))[1]) if spot_sym else None
        fut = _pack_quote(intl_all.get(fut_sym), _INTL_FUT.get(fut_sym, ("", ""))[0],
                          _INTL_FUT.get(fut_sym, ("", ""))[1]) if fut_sym else None
        cn = cn_all.get(cn_sym) if cn_sym else None
        if cn:
            cn = {
                "symbol": cn["symbol"], "name": _CN_FUT.get(cn_sym, ("", ""))[0] or cn["name"],
                "price": cn["price"], "prev_close": cn["prev_close"],
                "change_pct": cn["change_pct"], "open": cn["open"],
                "high": cn["high"], "low": cn["low"],
                "volume": cn.get("volume") or 0,
                "time": cn.get("time") or "", "unit": cn.get("unit") or "",
            }
        # 国内现货（只有黄金有）。
        # 🔴 只放「有真实公开报价」的品种。银行积存金 2026-11-21 已接上日金价聚合的真实
        #    逐家报价（工行 767.05 / 民生 759.85 / 浙商 756.03 @ 11:21，与京东金融 App 一致）。
        #    绝不能再拿 Au99.99 顶上去冒充各家 —— 那是 755.01，差 1~14 元/克，被判过「数据不对」。
        #    数据源挂了就一张卡都不出（只给一条说明），不降级成基准价。
        cn_spots = []
        cn_notice = ""
        if cfg.get("cn_spot") == "jd":
            if jd_gold:
                # 京东 series 是「近 2 日分时」，第一点（day_open）不是昨收。
                # 有上金所昨收就用它算涨跌幅，否则退回 day_open（口径差一点，但至少不是编的）。
                prev = (sge_spot or {}).get("prev_close") or jd_gold["day_open"]
                pct = round((jd_gold["price"] - prev) / prev * 100, 3) if prev else 0.0
                cn_spots.append({
                    "symbol": "Au9999", "name": "京东积存金 Au9999",
                    "price": jd_gold["price"], "prev_close": prev,
                    "change_pct": pct, "open": jd_gold["day_open"],
                    "high": None, "low": None,
                    "spread": jd_gold.get("spread"),
                    "time": jd_gold.get("ts") or "",
                    "unit": jd_gold.get("unit") or "元/克",
                    "basis": False,
                })
            # 六家银行积存金：各家自己的买卖报价（日金价聚合，1~2 分钟一跳）。
            # 2026-11-21 起有真实逐家数据，不再是「Au99.99 + 假点差」。
            bank_rows = bank_jcj_spots()
            for b in bank_rows:
                cn_spots.append(b)
            if bank_rows:
                cn_notice = ("银行积存金为各家自己的买卖报价（来源：日金价聚合，约 1~2 分钟一跳），"
                             "与上金所 Au99.99 的差额就是各家点差；历史日线该站只保留约 10 个交易日")
            elif sge_spot:
                # 源挂了：明确说拿不到，不给任何「近似价」
                cn_notice = ("银行积存金数据源暂时取不到，本次不显示各家报价；"
                             "参考上金所 Au99.99 基准 %.2f 元/克，各家实际报价 = 基准 + 自身点差"
                             % sge_spot["price"])
        cn_spot = cn_spots[0] if cn_spots else None

        etf_syms = cfg.get("etfs") or []
        stock_map = dict(cfg.get("stocks") or [])
        metals.append({
            "key": cfg["key"],
            "label": cfg["label"],
            "icon": cfg["icon"],
            "intl_spot": spot,
            "intl_fut": fut,
            "cn_fut": cn,
            "cn_spot": cn_spot,          # 旧字段：取第一张（京东），前端已改用 cn_spots
            "cn_spots": cn_spots,
            "cn_notice": cn_notice,      # 银行积存金说明（无公开逐行报价，只给口径，不造假卡）
            "etfs": _fetch_a_share(etf_syms),
            "stocks": _fetch_a_share(list(stock_map), stock_map),
        })

    gold_m = next((m for m in metals if m["key"] == "gold"), None) or {}
    silver_m = next((m for m in metals if m["key"] == "silver"), None) or {}

    # 京东积存金(元/克) 与纽约黄金(美元/盎司) 反推隐含汇率，便于交叉验证
    intl_gold = (gold_m.get("intl_fut") or {}).get("price")
    fx_note = None
    if jd_gold and intl_gold:
        fx_note = round(jd_gold["price"] * 31.1035 / intl_gold, 3)

    # 金银比（用伦敦现货，最标准的口径）
    ratio = None
    g_spot = (gold_m.get("intl_spot") or {}).get("price")
    s_spot = (silver_m.get("intl_spot") or {}).get("price")
    if g_spot and s_spot:
        ratio = round(g_spot / s_spot, 2)

    comex = [q for q in (gold_m.get("intl_fut"), silver_m.get("intl_fut")) if q]

    result = {
        "metals": metals,
        "implied_usd_cny": fx_note,
        "gold_silver_ratio": ratio,
        # ↓ 旧字段（card.py 的黄金小卡仍按这个读，别删）
        "jd_gold": jd_gold,
        "comex": comex,
        "gold_etfs": gold_m.get("etfs") or [],
        "related_stocks": gold_m.get("stocks") or [],
        "ts": int(time.time()),
    }

    # 任一关键块有数据即视为成功并写缓存；全空时返回旧缓存
    has_data = any(m.get("intl_spot") or m.get("intl_fut") or m.get("cn_fut")
                   or m.get("etfs") for m in metals)
    if has_data:
        ds.cache_set(key, result)
        return result
    if stale_data is not None:
        return stale_data
    return result
