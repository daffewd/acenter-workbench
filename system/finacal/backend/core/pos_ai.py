# -*- coding: utf-8 -*-
"""持仓下钻的 AI 分析：技术面 + 消息面 + 持仓面，先把真数据抓齐再说结论。

与 `llm_helper.analyze_stock` 的区别
------------------------------------
那份「持仓复盘」提示词的前提是「手上只有成交流水」，正文里**明令禁止**谈技术形态、
也不许编消息面（见 build_stock_prompt 的硬性要求）。但下钻里用户要的恰恰是
「细一些，结合消息面、技术面」，所以不能复用那份提示词 —— 必须先把这两块数据
真抓下来，再让模型基于它们说。

三块数据从哪来
--------------
- **技术面**：`data_service.get_kline()` 的日K 现算（MA5/10/20/60、RSI14、MACD、
  5/20/60 日涨跌幅、5日/20日均量之比、60 日区间位置、近 20 日高低作为支撑压力）。
  只算得出来的才给出，K 线不足 20 根直接判「未取到」。
- **消息面**：东财公告接口（np-anotice-stock，最近公告标题+日期）与东财新闻搜索
  （search-api-web，最近新闻标题+日期）。只取标题与日期，不取正文 —— 正文动辄几千字，
  塞进提示词既费 token 又容易把模型带跑。
- **持仓面**：客户端读屏那 8 列（成本价、现价、数量、盈亏），由前端透传。

🔴 原则：每一块都要能区分「取到了」和「没取到」。拿不到的维度写进提示词并明确禁止展开，
否则模型会用通用话术糊出一篇像模像样的分析 —— 那比不分析更糟。
"""

import json
import re
import time

import core.data_service as ds

_ANN_URL = "https://np-anotice-stock.eastmoney.com/api/security/ann"
_NEWS_URL = "https://search-api-web.eastmoney.com/search/jsonp"
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (finacal)",
    "Referer": "https://data.eastmoney.com/",
}

_TAG_RE = re.compile(r"<[^>]+>")


def _clean(s, limit=120):
    """去掉新闻/公告标题里的 HTML 标签与多余空白。"""
    t = _TAG_RE.sub("", str(s or "")).strip()
    t = re.sub(r"\s+", " ", t)
    return t[:limit]


# ── 消息面 ───────────────────────────────────────────────────────────────────

def fetch_announcements(code, limit=6):
    """最近公告（标题 + 公告日期）。失败返回空列表，调用方据此标「未取到」。"""
    r = ds._rate_limited_get(
        _ANN_URL,
        params={"sr": -1, "page_size": limit, "page_index": 1, "ann_type": "A",
                "client_source": "web", "stock_list": code},
        headers=_HEADERS, timeout=10, source="eastmoney")
    if r is None:
        return []
    try:
        d = r.json()
    except Exception:
        return []
    out = []
    for it in (((d or {}).get("data") or {}).get("list") or []):
        title = _clean(it.get("title"))
        if not title:
            continue
        out.append({
            "kind": "公告",
            "date": str(it.get("notice_date") or it.get("display_time") or "")[:10],
            "title": title,
        })
    return out[:limit]


def fetch_news(code, name, limit=8):
    """最近新闻（东财全站搜索，按时间倒序）。失败返回空列表。"""
    kw = (name or code or "").strip()
    if not kw:
        return []
    param = {
        "uid": "", "keyword": kw, "type": ["cmsArticleWebOld"],
        "client": "web", "clientType": "web", "clientVersion": "curr",
        "param": {"cmsArticleWebOld": {
            "searchScope": "default", "sort": "time", "pageIndex": 1,
            "pageSize": limit, "preTag": "", "postTag": "",
        }},
    }
    r = ds._rate_limited_get(
        _NEWS_URL, params={"cb": "cb", "param": json.dumps(param, ensure_ascii=False)},
        headers=_HEADERS, timeout=10, source="eastmoney")
    if r is None:
        return []
    text = r.text or ""
    m = re.match(r"^\s*cb\((.*)\)\s*;?\s*$", text, re.S)
    if not m:
        return []
    try:
        d = json.loads(m.group(1))
    except Exception:
        return []
    out = []
    for it in (((d.get("result") or {}).get("cmsArticleWebOld")) or []):
        title = _clean(it.get("title"))
        if not title:
            continue
        out.append({
            "kind": "新闻",
            "date": str(it.get("date") or "")[:10],
            "title": title,
        })
    return out[:limit]


# ── 技术面 ───────────────────────────────────────────────────────────────────

def _mean(xs):
    return sum(xs) / len(xs) if xs else None


def technical(code, need=130):
    """用日K 现算技术面。返回 dict，`ok=False` 表示 K 线不足（不是 0，是「没有」）。"""
    k = ds.get_kline(code, need) or []
    rows = [x for x in k if x.get("close")]
    if len(rows) < 20:
        return {"ok": False, "reason": "日K 不足 20 根，算不了均线/RSI（可能停牌或代码不对）"}

    closes = [float(x["close"]) for x in rows]
    highs = [float(x.get("high") or x["close"]) for x in rows]
    lows = [float(x.get("low") or x["close"]) for x in rows]
    vols = [float(x.get("volume") or 0) for x in rows]
    last = closes[-1]

    def ma(n):
        return round(_mean(closes[-n:]), 3) if len(closes) >= n else None

    def chg(n):
        if len(closes) <= n:
            return None
        base = closes[-1 - n]
        return round((last / base - 1) * 100, 2) if base else None

    win = min(60, len(closes))
    hi60, lo60 = max(highs[-win:]), min(lows[-win:])
    pos_pct = round((last - lo60) / (hi60 - lo60) * 100, 1) if hi60 > lo60 else None

    rsi = round(float(ds.calc_rsi(closes)), 1)
    try:
        dif, dea, hist = ds.calc_macd(closes)
        macd = {"dif": round(dif, 4), "dea": round(dea, 4), "hist": round(hist, 4)}
    except Exception:
        macd = None

    vol5 = _mean(vols[-5:]) if len(vols) >= 5 else None
    vol20 = _mean(vols[-20:]) if len(vols) >= 20 else None
    vol_ratio = round(vol5 / vol20, 2) if (vol5 and vol20) else None

    return {
        "ok": True,
        "bars": len(rows),
        "last_date": rows[-1].get("date"),
        "last": round(last, 3),
        "ma5": ma(5), "ma10": ma(10), "ma20": ma(20), "ma60": ma(60),
        "rsi14": rsi,
        "macd": macd,
        "chg5": chg(5), "chg20": chg(20), "chg60": chg(60),
        "high60": round(hi60, 3), "low60": round(lo60, 3), "pos60": pos_pct,
        "support20": round(min(lows[-20:]), 3),
        "resist20": round(max(highs[-20:]), 3),
        "vol_ratio": vol_ratio,
    }


# ── 组装 ─────────────────────────────────────────────────────────────────────

def build_context(code, name="", pos=None):
    """抓齐三块数据。任何一块失败都不抛，只在结果里标明「未取到」。"""
    pos = pos or {}
    t = technical(code)
    ann = fetch_announcements(code)
    news = fetch_news(code, name)
    return {
        "code": code,
        "name": name,
        "pos": pos,
        "tech": t,
        "ann": ann,
        "news": news,
        "asof": time.strftime("%Y-%m-%d %H:%M"),
    }


def _num(v, digits=2, suffix=""):
    if v is None:
        return "—"
    try:
        return ("%." + str(digits) + "f") % float(v) + suffix
    except (TypeError, ValueError):
        return "—"


def build_prompt(ctx):
    """拼提示词。分节给数据，并明确「没有的维度不许展开」。"""
    code = ctx.get("code") or ""
    name = ctx.get("name") or ""
    pos = ctx.get("pos") or {}
    t = ctx.get("tech") or {}
    ann = ctx.get("ann") or []
    news = ctx.get("news") or []

    L = []
    L.append("你是 A 股持仓诊断助手。下面是这只票**真实抓取**到的数据，请据此做一份偏细的诊断。")
    L.append("")
    L.append("【标的】%s %s    （数据截至 %s）" % (code, name, ctx.get("asof")))
    L.append("")

    # 持仓面
    qty = pos.get("qty")
    cost = pos.get("cost")
    price = pos.get("price")
    L.append("【持仓面】（来自东财客户端读屏，用户真实持仓）")
    if qty is not None:
        L.append("- 持仓数量 %s 股；成本价 %s 元（⚠️ 东财口径是**摊薄成本**，已把历史卖出盈亏摊到剩余持仓，"
                 "不等于买入均价）；现价 %s 元"
                 % (_num(qty, 0), _num(cost, 3), _num(price, 3)))
        if pos.get("pnl") is not None:
            L.append("- 浮动盈亏 %s 元（%s%%）"
                     % (_num(pos.get("pnl")), _num(pos.get("pct"), 2)))
        if pos.get("share") is not None:
            L.append("- 该持仓占全部持仓市值的 %s%%" % _num(pos.get("share"), 1))
    else:
        L.append("- 未取到（只做纯技术面/消息面判断，不要谈这位用户的成本与浮亏）")
    L.append("")

    # 技术面
    L.append("【技术面】（由日K 现算，非模型推测）")
    if t.get("ok"):
        L.append("- 最新收盘 %s 元（%s），样本 %s 根日K" % (_num(t.get("last"), 3), t.get("last_date"), t.get("bars")))
        L.append("- 均线：MA5 %s / MA10 %s / MA20 %s / MA60 %s"
                 % (_num(t.get("ma5"), 3), _num(t.get("ma10"), 3), _num(t.get("ma20"), 3), _num(t.get("ma60"), 3)))
        L.append("- 涨跌幅：近5日 %s%% / 近20日 %s%% / 近60日 %s%%"
                 % (_num(t.get("chg5")), _num(t.get("chg20")), _num(t.get("chg60"))))
        L.append("- RSI(14) %s；MACD：DIF %s / DEA %s / 柱 %s"
                 % (_num(t.get("rsi14"), 1),
                    _num((t.get("macd") or {}).get("dif"), 4),
                    _num((t.get("macd") or {}).get("dea"), 4),
                    _num((t.get("macd") or {}).get("hist"), 4)))
        L.append("- 区间：60日高 %s / 60日低 %s，现价处于区间 %s%% 分位"
                 % (_num(t.get("high60"), 3), _num(t.get("low60"), 3), _num(t.get("pos60"), 1)))
        L.append("- 近20日支撑 %s / 压力 %s" % (_num(t.get("support20"), 3), _num(t.get("resist20"), 3)))
        L.append("- 量能：近5日均量为近20日均量的 %s 倍（>1 放量，<1 缩量）" % _num(t.get("vol_ratio")))
    else:
        L.append("- 未取到：%s。**不要**谈均线、形态、指标、量能。" % (t.get("reason") or "行情缺失"))
    L.append("")

    # 消息面
    L.append("【消息面】（东财公告 + 新闻标题，仅标题与日期，没有正文）")
    if ann:
        L.append("- 最近公告：")
        for a in ann:
            L.append("  · %s %s" % (a.get("date") or "—", a.get("title")))
    else:
        L.append("- 最近公告：未取到")
    if news:
        L.append("- 最近新闻：")
        for n in news:
            L.append("  · %s %s" % (n.get("date") or "—", n.get("title")))
    else:
        L.append("- 最近新闻：未取到")
    L.append("")

    L.append("请按下面 6 节输出，简体中文，短句 + 分点，全文 700~950 字，不要表格和 Markdown 标题：")
    L.append("1) 一句话结论：当前该继续持有、减仓还是观察，先给判断再给理由。")
    L.append("2) 技术面解读：结合上面的均线排列、RSI、MACD、量能、区间分位，说清现在是强势/弱势/震荡，"
             "并点明具体价位（支撑、压力、均线附近）。数字要引用上面给的，不许另编。")
    L.append("3) 消息面解读：把公告和新闻标题归成 2~3 类（业绩/监管/分红/行业政策/人事等），"
             "说清对这只票是偏正面、偏负面还是中性，以及影响是短期还是中期。"
             "**只能引用上面列出的标题**，标题没提到的事一律不许写。")
    L.append("4) 持仓面评估：结合成本价、现价、浮亏幅度和仓位占比，判断这笔仓位属于「浅套可等」还是"
             "「深套需处理」，并说明判断依据（如浮亏已超过 30% 且跌破 MA60）。")
    L.append("5) 操作方案：给 2~3 个可选方案，每个都要写清触发条件（跌破/站上某个具体价位，或仓位降到多少）"
             "和对应动作，不要只写「注意风险」这种空话。")
    L.append("6) 风险提示：只写这只票真实存在的风险（读屏成本口径、ETF 无基本面、公告未体现的风险等）。")
    L.append("")
    L.append("硬性要求：")
    L.append("- 只用上面给的数据。没给的维度（财报、估值、机构评级、主力资金流向、行业排名）一律不许提；")
    L.append("- **不要**对「基本面 / 业绩 / 分红预期 / 估值高低」做任何判断性表述"
             "（例如「基本面稳健」「分红预期好」「估值便宜」）—— "
             "公告标题里写了什么就只复述什么，标题没写的一律不提；")
    L.append("- 消息面只能引用列出的标题，不许推测标题以外的内容，也不许写「市场传闻」「据悉」这类无源表述；")
    L.append("- 技术面数字必须和上面一致，不许四舍五入到失真；")
    L.append("- 纯文本输出：**不要用 `**` 加粗、不要 Markdown 标题（#）、不要表格和代码块**；"
             "分段用「1) 2) 3)」，结论段用一句话说完；结尾必须写「以上不构成投资建议」。")
    return "\n".join(L)


def analyze(code, name="", pos=None):
    """抓数据 + 调模型。异常向上抛，由路由层转成友好文案。"""
    from llm_client import chat_chain

    ctx = build_context(code, name, pos)
    prompt = build_prompt(ctx)
    text, used = chat_chain(
        [{"role": "user", "content": prompt}],
        temperature=0.55, max_tokens=1800, source="pos_ai",
        validate=lambda s: len((s or "").strip()) >= 300,
    )
    return {
        "code": code,
        "name": name,
        "text": text,
        "llm_provider": used,
        "tech": ctx.get("tech"),
        "ann": ctx.get("ann"),
        "news": ctx.get("news"),
        "generated_at": time.time(),
        "asof": ctx.get("asof"),
    }
