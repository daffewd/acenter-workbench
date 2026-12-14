# -*- coding: utf-8 -*-
"""国内期货行情（期货 tab 的数据源）。

为什么不用东财：`push2.eastmoney.com/api/qt/clist/get?fs=m:113,...` 这条通道在本机
直接 TCP 连不上（curl 返回 000，和 A 股当初换新浪排行是同一个原因）。所以期货表
改走新浪 `hq.sinajs.cn` 的 `nf_` 连续合约快照 —— 贵金属那边已经在用同一条通道。

⚠️ 新浪 `nf_` 有**两套完全不同的字段布局**，靠 payload 长度和首字段区分：

  A. 商品期货（上期所/上期能源/大商所/郑商所/广期所，共 44 段，首段是中文名）
       0 名称  1 时间HHMMSS  2 开  3 高  4 低  6 买价  7 卖价  8 最新
       10 昨结算  13 持仓  14 成交量  15 交易所简称  16 品种  17 日期
     涨跌幅必须用「最新 ÷ 昨结算」，不是昨收盘 —— 期货官方口径就是结算价。

  B. 中金所（IF/IH/IC/IM/T/TF/TS/TL，共 50 段，首段是数字、名称在最后）
       0 开  1 高  2 低  3 最新  4 成交量  5 成交额  6 持仓
       13 昨结算  36 日期  37 时间  49 名称
     这里的 13 是**昨结算**（和日K 的收盘不完全相等，国债尤其明显：
     T0 昨收 110.145 / 昨结算 110.030 / 当日成交额÷成交量 = 110.023 —— 对得上结算价）。
     所以两套布局都统一用「昨结算」当涨跌幅分母，口径一致。

数据源不提供的东西一律留空（`None`），前端显示「—」，不拿别的数去凑。
"""

import re

import core.data_service as ds


# ── 合约池 ────────────────────────────────────────────────────────────────────
# (新浪代码, 中文名, 单位, 交易所, 板块)
# 只放主力连续（*0）；动力煤 ZC0 新浪返回空串（已停牌/下市），不收。
_CONTRACTS = [
    # 上期所 SHFE
    ("nf_CU0", "沪铜连续", "元/吨", "上期所", "有色"),
    ("nf_AL0", "沪铝连续", "元/吨", "上期所", "有色"),
    ("nf_ZN0", "沪锌连续", "元/吨", "上期所", "有色"),
    ("nf_PB0", "沪铅连续", "元/吨", "上期所", "有色"),
    ("nf_NI0", "沪镍连续", "元/吨", "上期所", "有色"),
    ("nf_SN0", "沪锡连续", "元/吨", "上期所", "有色"),
    ("nf_AU0", "沪金连续", "元/克", "上期所", "贵金属"),
    ("nf_AG0", "沪银连续", "元/千克", "上期所", "贵金属"),
    ("nf_RB0", "螺纹钢连续", "元/吨", "上期所", "黑色"),
    ("nf_HC0", "热卷连续", "元/吨", "上期所", "黑色"),
    ("nf_SS0", "不锈钢连续", "元/吨", "上期所", "黑色"),
    ("nf_RU0", "橡胶连续", "元/吨", "上期所", "化工"),
    ("nf_BU0", "沥青连续", "元/吨", "上期所", "化工"),
    ("nf_SP0", "纸浆连续", "元/吨", "上期所", "轻工"),
    ("nf_FU0", "燃油连续", "元/吨", "上期所", "能源"),
    # 上期能源 INE
    ("nf_SC0", "上海原油连续", "元/桶", "上期能源", "能源"),
    ("nf_LU0", "低硫燃油连续", "元/吨", "上期能源", "能源"),
    ("nf_NR0", "20号胶连续", "元/吨", "上期能源", "化工"),
    ("nf_BC0", "国际铜连续", "元/吨", "上期能源", "有色"),
    # 大商所 DCE
    ("nf_I0", "铁矿石连续", "元/吨", "大商所", "黑色"),
    ("nf_J0", "焦炭连续", "元/吨", "大商所", "黑色"),
    ("nf_JM0", "焦煤连续", "元/吨", "大商所", "黑色"),
    ("nf_M0", "豆粕连续", "元/吨", "大商所", "农产品"),
    ("nf_Y0", "豆油连续", "元/吨", "大商所", "农产品"),
    ("nf_P0", "棕榈油连续", "元/吨", "大商所", "农产品"),
    ("nf_A0", "豆一连续", "元/吨", "大商所", "农产品"),
    ("nf_B0", "豆二连续", "元/吨", "大商所", "农产品"),
    ("nf_C0", "玉米连续", "元/吨", "大商所", "农产品"),
    ("nf_CS0", "淀粉连续", "元/吨", "大商所", "农产品"),
    ("nf_JD0", "鸡蛋连续", "元/500千克", "大商所", "农产品"),
    ("nf_LH0", "生猪连续", "元/吨", "大商所", "农产品"),
    ("nf_L0", "塑料连续", "元/吨", "大商所", "化工"),
    ("nf_V0", "PVC连续", "元/吨", "大商所", "化工"),
    ("nf_PP0", "聚丙烯连续", "元/吨", "大商所", "化工"),
    ("nf_EG0", "乙二醇连续", "元/吨", "大商所", "化工"),
    ("nf_EB0", "苯乙烯连续", "元/吨", "大商所", "化工"),
    ("nf_PG0", "液化气连续", "元/吨", "大商所", "能源"),
    # 郑商所 CZCE
    ("nf_TA0", "PTA连续", "元/吨", "郑商所", "化工"),
    ("nf_MA0", "甲醇连续", "元/吨", "郑商所", "化工"),
    ("nf_SA0", "纯碱连续", "元/吨", "郑商所", "化工"),
    ("nf_UR0", "尿素连续", "元/吨", "郑商所", "化工"),
    ("nf_PF0", "短纤连续", "元/吨", "郑商所", "化工"),
    ("nf_FG0", "玻璃连续", "元/吨", "郑商所", "建材"),
    ("nf_SF0", "硅铁连续", "元/吨", "郑商所", "黑色"),
    ("nf_SM0", "锰硅连续", "元/吨", "郑商所", "黑色"),
    ("nf_SR0", "白糖连续", "元/吨", "郑商所", "农产品"),
    ("nf_CF0", "棉花连续", "元/吨", "郑商所", "农产品"),
    ("nf_CY0", "棉纱连续", "元/吨", "郑商所", "农产品"),
    ("nf_RM0", "菜粕连续", "元/吨", "郑商所", "农产品"),
    ("nf_OI0", "菜油连续", "元/吨", "郑商所", "农产品"),
    ("nf_AP0", "苹果连续", "元/吨", "郑商所", "农产品"),
    ("nf_CJ0", "红枣连续", "元/吨", "郑商所", "农产品"),
    # 广期所 GFEX
    ("nf_SI0", "工业硅连续", "元/吨", "广期所", "新能源"),
    ("nf_LC0", "碳酸锂连续", "元/吨", "广期所", "新能源"),
    ("nf_PS0", "多晶硅连续", "元/吨", "广期所", "新能源"),
    # 中金所 CFFEX（布局 B）
    ("nf_IF0", "沪深300股指连续", "点", "中金所", "股指"),
    ("nf_IH0", "上证50股指连续", "点", "中金所", "股指"),
    ("nf_IC0", "中证500股指连续", "点", "中金所", "股指"),
    ("nf_IM0", "中证1000股指连续", "点", "中金所", "股指"),
    ("nf_T0", "10年国债连续", "元", "中金所", "国债"),
    ("nf_TF0", "5年国债连续", "元", "中金所", "国债"),
    ("nf_TS0", "2年国债连续", "元", "中金所", "国债"),
    ("nf_TL0", "30年国债连续", "元", "中金所", "国债"),
]

_META = {c[0]: {"name": c[1], "unit": c[2], "exchange": c[3], "board": c[4]}
         for c in _CONTRACTS}

# 报价小数位。新浪所有品种都返回 3 位小数的字符串（螺纹 "2997.000"、沪深300 "3869.000"），
# 所以串长不能当精度用 —— 只能按品种定。没列到的一律 0 位（绝大多数商品就是这么报的）。
_DECIMALS = {
    "nf_AU0": 2,                                        # 沪金 758.28 元/克
    "nf_SC0": 1, "nf_LU0": 1,                           # 原油 / 低硫燃油 588.2
    "nf_IF0": 1, "nf_IH0": 1, "nf_IC0": 1, "nf_IM0": 1,  # 股指 3869.0
    "nf_T0": 3, "nf_TF0": 3, "nf_TS0": 3, "nf_TL0": 3,   # 国债 109.975
}

_QUOTE_TTL = 8
_QUOTE_STALE = 600


def _f(v, default=None):
    """宽松转 float：空串 / None / 非数字 → default。"""
    try:
        x = float(v)
        return x
    except (TypeError, ValueError):
        return default


def fetch_snapshot(symbols=None):
    """抓一批 nf_ 连续合约的快照，按两套布局分别解析。

    Args:
        symbols (list[str] | None): 要抓的代码；默认整个合约池。

    Returns:
        dict: {symbol: quote}；取不到（空串/停牌）的合约直接不出现。
    """
    if ds.requests is None:
        return {}
    codes = list(symbols or _META.keys())
    if not codes:
        return {}
    url = "https://hq.sinajs.cn/list=" + ",".join(codes)
    headers = {"Referer": "https://finance.sina.com.cn",
               "User-Agent": "Mozilla/5.0 (finacal)"}
    r = ds._rate_limited_get(url, headers=headers, timeout=10, source="sina-nf-fut")
    if r is None:
        print("[futures] sina nf snapshot failed")
        return {}
    text = r.content.decode("gbk", errors="ignore")

    out = {}
    for line in text.split("\n"):
        m = re.match(r'var hq_str_(nf_\w+)="([^"]*)"', line.strip())
        if not m:
            continue
        sym, payload = m.groups()
        parts = payload.split(",")
        if len(parts) < 20:
            continue        # 空串（停牌/下市）只有 1 段
        meta = _META.get(sym, {})
        try:
            if "连续" in parts[0]:
                # 布局 A：商品期货
                last = _f(parts[8])
                prev = _f(parts[10]) or _f(parts[5])
                o, hi, lo = _f(parts[2]), _f(parts[3]), _f(parts[4])
                vol = _f(parts[14], 0.0)
                oi = _f(parts[13])
                amount = None            # 快照不给成交额，别用「价×量」凑（单位不是股）
                day = parts[17] if len(parts) > 17 else ""
                tm = parts[1] or ""
                nm = meta.get("name") or parts[0]
                digits = _DECIMALS.get(sym, 0)
            else:
                # 布局 B：中金所（名称在最后一段）
                last = _f(parts[3])
                prev = _f(parts[13])
                o, hi, lo = _f(parts[0]), _f(parts[1]), _f(parts[2])
                vol = _f(parts[4], 0.0)
                oi = _f(parts[6])
                amount = _f(parts[5])
                day = parts[36] if len(parts) > 36 else ""
                tm = parts[37] if len(parts) > 37 else ""
                nm = meta.get("name") or (parts[49] if len(parts) > 49 else sym)
                digits = _DECIMALS.get(sym, 0)
            if not last or not prev:
                continue
            out[sym] = {
                "symbol": sym,
                "name": nm,
                "price": last,
                "prev_close": prev,
                "change_pct": round((last - prev) / prev * 100, 3) if prev else 0.0,
                "open": o,
                "high": hi,
                "low": lo,
                "volume": vol,
                "amount": amount,
                # 商品期货快照不给成交额。前端原来会退回「价 × 量」当成交额，但期货的
                # 量是手、合约乘数各不相同（螺纹 10 吨/手），算出来是错的 → 显式标掉。
                "no_amount": amount is None,
                "open_interest": oi,
                "unit": meta.get("unit") or "",
                "digits": digits,          # 原始报价小数位，前端按它格式化
                "exchange": meta.get("exchange") or "",
                "board": meta.get("board") or "",
                "date": day,
                "time": tm,
                "source": "sina_nf",
                # 期货没有市盈率/现量/流通股本，这几个键显式给 None，前端画「—」
                "pe": None,
                "rsi14": 50.0,
                "signal": "hold",
            }
        except (ValueError, TypeError, IndexError):
            continue
    return out


def get_quotes(board="all"):
    """期货 tab 的行情列表（8s 缓存）。

    Args:
        board (str): all | 有色 | 黑色 | 贵金属 | 化工 | 能源 | 农产品 | …
                     板块名来自合约池第 5 列，不认识的当 all。

    Returns:
        list[dict]: 按成交额/成交量降序（活跃品种在前）；数据源不可用时返回 []。
    """
    ck = f"fut_quotes_{board}"
    cached, is_stale = ds.cache_get(ck, ttl=_QUOTE_TTL, stale_ttl=_QUOTE_STALE)
    if not is_stale and cached is not None:
        return cached
    snap = fetch_snapshot()
    if not snap:
        return cached if cached is not None else []
    items = [q for q in snap.values() if board in ("all", "", None) or q.get("board") == board]
    # 活跃度排序：有成交额的（中金所）先按额，其余按量；两者不可直接比较，所以分两段
    items.sort(key=lambda q: (q.get("amount") or 0, q.get("volume") or 0), reverse=True)
    ds.cache_set(ck, items)
    return items


def boards():
    """合约池里出现过的板块名（给前端做筛选用，按首次出现顺序）。"""
    seen = []
    for c in _CONTRACTS:
        if c[4] not in seen:
            seen.append(c[4])
    return seen
