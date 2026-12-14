"""行情数据拉取、缓存与技术指标计算服务。

提供给 app.py 及各 Blueprint 注入使用，不依赖 Flask。
"""

import os
import json
import time
import threading
import random

try:
    import requests
except ImportError:
    requests = None

# ── zzshare 配置 ──────────────────────────────────────────────────────────────
ZZSHARE_BASE = "https://api.zizizaizai.com"
ZZSHARE_TOKEN = os.environ.get(
    "ZZSHARE_TOKEN",
    "70318a7162145a325468cda2fe4211ebeb04ed824f5bb68e07841ca66521cb8f",
)
ZZSHARE_A_EXCHANGES = ("SS", "KSH", "SZ", "GEM", "BJ")


# ── 内存缓存（stale-while-revalidate） ───────────────────────────────────────
_cache = {}


# ── HTTP 节流：迁移 a-stock-data 的"东财只走独有数据且限流"原则 ───────────────
_eastmoney_lock = threading.Lock()
_eastmoney_last_call = 0.0
EASTMONEY_MIN_INTERVAL = float(os.environ.get("EASTMONEY_MIN_INTERVAL", "1.05"))
EASTMONEY_JITTER = float(os.environ.get("EASTMONEY_JITTER", "0.25"))


def _rate_limited_get(url, params=None, headers=None, timeout=15, source="generic"):
    """GET wrapper with source-specific throttling and API accounting.

    网络策略：优先直连（绕过本机可能存在的坏代理，如 127.0.0.1:7890，
    否则 Sina/东财域名解析会被代理阻断导致"没有实时行情"）；
    若直连失败（如防火墙禁止直连、必须走代理）则回退到系统环境变量里的代理。
    两种网络环境都能覆盖，避免"没有实时行情"随环境变化而复现。
    """
    if requests is None:
        return None
    if source == "eastmoney":
        global _eastmoney_last_call
        with _eastmoney_lock:
            elapsed = time.time() - _eastmoney_last_call
            wait = EASTMONEY_MIN_INTERVAL + random.random() * EASTMONEY_JITTER - elapsed
            if wait > 0:
                time.sleep(wait)
            _eastmoney_last_call = time.time()
    last_err = None
    # 优先直连，失败再回退系统代理（None = 使用环境 HTTP_PROXY/HTTPS_PROXY）
    for proxies in ({"http": None, "https": None}, None):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=timeout,
                             proxies=proxies)
            record_api_call(success=(200 <= getattr(r, "status_code", 0) < 400))
            return r
        except Exception as e:
            last_err = e
            continue
    print(f"[HTTP {source}] both direct and proxy failed: {last_err}")
    record_api_call(success=False)
    return None


def cache_get(key, ttl, stale_ttl=None):
    """从内存缓存读取数据。

    Args:
        key (str): 缓存 key。
        ttl (float): 新鲜期（秒）；在此期间直接返回。
        stale_ttl (float | None): 过期兜底期（秒）；超过 ttl 但未超过此值时
            仍返回旧数据并标记为 stale。

    Returns:
        tuple[Any, bool]: (data, is_stale)。无数据时返回 (None, False)。
    """
    entry = _cache.get(key)
    if not entry:
        return None, False
    age = time.time() - entry[0]
    if age < ttl:
        return entry[1], False
    if stale_ttl and age < stale_ttl:
        return entry[1], True
    return None, False


def cache_peek(key):
    """无视 TTL 读取缓存内容（可能已过期），用于上游失败时沿用上一次成功数据。"""
    entry = _cache.get(key)
    return entry[1] if entry else None


def cache_set(key, data):
    """写入内存缓存。

    Args:
        key (str): 缓存 key。
        data (Any): 要缓存的数据。
    """
    _cache[key] = (time.time(), data)


# ── API 调用统计 ──────────────────────────────────────────────────────────────
_api_stats = {
    'date': '',
    'total_today': 0,
    'minute_log': [],
    'last_success': 0,
    'last_fail': 0,
    'fail_count': 0,
}
_api_stats_lock = threading.Lock()


def record_api_call(success=True):
    """记录一次外部 API 调用，更新调用统计。

    Args:
        success (bool): 调用是否成功，默认 True。
    """
    with _api_stats_lock:
        today = time.strftime('%Y-%m-%d')
        if _api_stats['date'] != today:
            _api_stats['date'] = today
            _api_stats['total_today'] = 0
            _api_stats['fail_count'] = 0
        _api_stats['total_today'] += 1
        now_ts = time.time()
        _api_stats['minute_log'].append(now_ts)
        cutoff = now_ts - 300
        _api_stats['minute_log'] = [t for t in _api_stats['minute_log'] if t > cutoff]
        if success:
            _api_stats['last_success'] = now_ts
        else:
            _api_stats['last_fail'] = now_ts
            _api_stats['fail_count'] += 1


# ── 地址辅助 ─────────────────────────────────────────────────────────────────
def _to_ts_code(symbol):
    s = symbol.strip()
    if s.startswith(("4", "8")) or s.startswith(("920", "92")):
        return f"{s}.BJ"
    if s.startswith(("60", "68", "51", "58", "11", "13", "9")):
        return f"{s}.SH"
    return f"{s}.SZ"


def _sina_prefix(symbol):
    s = symbol.strip()
    if s.startswith(("4", "8")) or s.startswith(("920", "92")):
        return f"bj{s}"
    # 5xxxxx 全是沪市场内基金（50/51/52/56/58 都有），只写 51/58 会把
    # 560390、520920 这类新 ETF 误发成 sz560390 —— 新浪原样返回空，行就整排「—」。
    if s.startswith(("60", "68", "5", "11", "13", "9")):
        return f"sh{s}"
    return f"sz{s}"


def _looks_like_us(symbol):
    """美股裸代码判定：大写字母开头、可含数字/点/短横（AAPL、BRK.B、BF-B）。

    A 股/港股/指数代码要么全数字、要么带 sh/sz/bj/hk 小写前缀，不会撞上。
    """
    import re
    return bool(re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", symbol or ""))


# ── 东方财富 ──────────────────────────────────────────────────────────────────
def fetch_eastmoney(url, params, timeout=15):
    """调用东方财富 API 并记录统计。

    Args:
        url (str): 请求 URL。
        params (dict): 查询参数。
        timeout (int): 超时秒数，默认 15。

    Returns:
        dict | None: 解析后的 JSON；失败返回 None。
    """
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
        'Referer': 'https://quote.eastmoney.com/',
        'Accept': '*/*',
    }
    r = _rate_limited_get(url, params=params, headers=headers, timeout=timeout, source="eastmoney")
    if r is None:
        return None
    try:
        return r.json()
    except Exception as e:
        print(f"[EastMoney JSON Error] {e}")
        record_api_call(success=False)
        return None


# ── zzshare ───────────────────────────────────────────────────────────────────
def fetch_zzshare_a_stocks():
    """从 zzshare 拉取全市场 A 股名册（5 次请求 ≈ 1s，~5500 只）。

    Returns:
        list[dict]: 每项包含 symbol / name；失败返回空列表。
    """
    if requests is None:
        return []
    headers = {"sdk-key": ZZSHARE_TOKEN, "User-Agent": "finacal/1.0"}
    rows = []
    seen = set()
    for ex in ZZSHARE_A_EXCHANGES:
        try:
            r = requests.get(
                f"{ZZSHARE_BASE}/v3/open/stocks/list",
                params={"exchange": ex, "list_status": "L", "format": "records"},
                headers=headers, timeout=15,
            )
            data = (r.json() or {}).get("data") or {}
            for item in (data.get("list") or []):
                code = (item.get("code") or "").strip()
                name = (item.get("name") or "").strip()
                if code and name and code not in seen:
                    rows.append({"symbol": code, "name": name})
                    seen.add(code)
        except Exception as e:
            print(f"[zzshare] {ex} failed: {e}")
    return rows


def fetch_zzshare_kline(symbol, days=30):
    """从 zzshare 获取 A 股日K线（最近 days 根）。

    Args:
        symbol (str): A 股代码。
        days (int): 需要的 K 线根数，默认 30。

    Returns:
        list[dict]: K 线列表 [{date, open, close, high, low, volume}]；失败返回空列表。
    """
    if requests is None:
        return []
    from datetime import datetime, timedelta
    end = datetime.now()
    span = int(days * 1.5) if days <= 200 else min(int(days * 1.3), 1450)
    start = end - timedelta(days=span)
    ts_code = _to_ts_code(symbol)
    headers = {"sdk-key": ZZSHARE_TOKEN, "User-Agent": "finacal/1.0"}
    try:
        r = requests.get(
            f"{ZZSHARE_BASE}/v3/market/kline/day/{ts_code}",
            params={"get_type": "range", "start_date": start.strftime("%Y%m%d"),
                    "end_date": end.strftime("%Y%m%d"), "candle_mode": 0},
            headers=headers, timeout=15,
        )
        klines = (r.json() or {}).get("data", {}).get("list") or []
    except Exception as e:
        print(f"[zzshare-kline] {symbol} failed: {e}")
        return []
    records = []
    for item in klines[-days:]:
        try:
            d = str(item.get("trade_date", ""))
            records.append({
                "date": f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else d,
                "open": float(item.get("open", 0)),
                "close": float(item.get("close", 0)),
                "high": float(item.get("high", 0)),
                "low": float(item.get("low", 0)),
                "volume": float(item.get("volume", 0)),
            })
        except (ValueError, TypeError):
            continue
    return records


# ── Sina ──────────────────────────────────────────────────────────────────────
def fetch_sina_quotes(symbols, batch_size=200):
    """批量拉取 A股 实时行情（新浪 hq.sinajs.cn）。

    Args:
        symbols (list[str]): A 股代码列表。
        batch_size (int): 单次请求最多代码数，默认 200。

    Returns:
        dict[str, dict]: {symbol: {price, prev_close, open, high, low, volume,
            change_pct, name}}；失败返回空 dict。
    """
    if requests is None or not symbols:
        return {}
    import re
    result = {}
    headers = {"Referer": "https://finance.sina.com.cn", "User-Agent": "Mozilla/5.0 (finacal)"}
    pat = re.compile(r'var hq_str_([a-z]+\d+)="([^"]*)"')
    for i in range(0, len(symbols), batch_size):
        batch = symbols[i:i + batch_size]
        url = "http://hq.sinajs.cn/list=" + ",".join(_sina_prefix(s) for s in batch)
        r = _rate_limited_get(url, headers=headers, timeout=8, source="sina")
        if r is None:
            print(f"[sina] batch {i} failed")
            continue
        try:
            text = r.content.decode("gbk", errors="ignore")
        except Exception as e:
            print(f"[sina] batch {i} decode failed: {e}")
            continue
        for line in text.split("\n"):
            m = pat.match(line.strip())
            if not m:
                continue
            qid, payload = m.groups()
            sym = qid[2:]
            parts = payload.split(",")
            if len(parts) < 6:
                continue
            try:
                name = parts[0]
                op = float(parts[1] or 0)
                prev = float(parts[2] or 0)
                price = float(parts[3] or 0)
                high = float(parts[4] or 0)
                low = float(parts[5] or 0)
                vol = float(parts[8] or 0) if len(parts) > 8 else 0
            except (ValueError, TypeError):
                continue
            if price == 0:
                continue
            if prev == 0:
                prev = price
            result[sym] = {
                "symbol": sym, "name": name,
                "price": price, "prev_close": prev,
                "open": op, "high": high, "low": low, "volume": vol,
                "change_pct": round((price - prev) / prev * 100 if prev else 0, 3),
                "rsi14": 50.0, "signal": "hold",
            }
    return result


def _tencent_prefix(symbol):
    """Return Tencent quote prefix for an A-share symbol."""
    s = str(symbol or "").strip()
    if s.startswith(("4", "8", "920", "92")):
        return "bj" + s
    if s.startswith(("6", "9", "5", "11", "13")):
        return "sh" + s
    return "sz" + s


def _to_float(value):
    if value in ("", None, "-"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def fetch_tencent_quotes(symbols, batch_size=80):
    """批量拉取腾讯财经 A 股行情和估值字段。

    迁移自 a-stock-data 的腾讯字段映射。返回字段单位保持 finacal 约定：
    mkt_cap/circ_mc 为"元"，turnover 为"元"，换手率/涨跌幅为百分比。
    """
    if requests is None or not symbols:
        return {}
    out = {}
    headers = {"User-Agent": "Mozilla/5.0 (finacal)", "Referer": "https://gu.qq.com/"}
    for i in range(0, len(symbols), batch_size):
        batch = symbols[i:i + batch_size]
        url = "https://qt.gtimg.cn/q=" + ",".join(_tencent_prefix(s) for s in batch)
        r = _rate_limited_get(url, headers=headers, timeout=10, source="tencent")
        if r is None:
            continue
        try:
            text = r.content.decode("gbk", errors="ignore")
        except Exception:
            text = getattr(r, "text", "") or ""
        for line in text.strip().split(";"):
            if not line.strip() or "=" not in line or '"' not in line:
                continue
            key = line.split("=")[0].split("_")[-1]
            vals = line.split('"')[1].split("~")
            if len(vals) < 53:
                continue
            code = key[2:]
            price = _to_float(vals[3]) or 0
            if price <= 0:
                continue
            amount_wan = _to_float(vals[37])
            # 腾讯 qt 串里 **44 = 流通市值、45 = 总市值**（老代码写反了：
            # 中国铝业会显示「总市值 1053 亿 / 流通市值 1368 亿」，总市值比流通还小）。
            circ_mc_yi = _to_float(vals[44])
            mkt_cap_yi = _to_float(vals[45])
            out[code] = {
                "symbol": code,
                "name": vals[1],
                "price": price,
                "prev_close": _to_float(vals[4]) or price,
                "open": _to_float(vals[5]) or 0,
                "change_amt": _to_float(vals[31]) or 0,
                "change_pct": _to_float(vals[32]) or 0,
                "high": _to_float(vals[33]) or 0,
                "low": _to_float(vals[34]) or 0,
                "turnover": amount_wan * 10000 if amount_wan is not None else None,
                "turnover_rate": _to_float(vals[38]),
                "pe": _to_float(vals[39]),
                "amplitude": _to_float(vals[43]),
                "mkt_cap": mkt_cap_yi * 100000000 if mkt_cap_yi is not None else None,
                "circ_mc": circ_mc_yi * 100000000 if circ_mc_yi is not None else None,
                "pb": _to_float(vals[46]),
                "limit_up": _to_float(vals[47]),
                "limit_down": _to_float(vals[48]),
                "vol_ratio": _to_float(vals[49]),
                "pe_static": _to_float(vals[52]),
                "source": "tencent",
            }
    return out


def fetch_tencent_a_share_basic(symbols):
    """Return Tencent valuation/basic fields keyed by symbol."""
    quotes = fetch_tencent_quotes(symbols)
    basic = {}
    for sym, row in quotes.items():
        basic[sym] = {
            "pe": row.get("pe"),
            "pb": row.get("pb"),
            "mkt_cap": row.get("mkt_cap"),
            "circ_mc": row.get("circ_mc"),
            "turnover_rate": row.get("turnover_rate"),
            "vol_ratio": row.get("vol_ratio"),
            "turnover": row.get("turnover"),
            "amplitude": row.get("amplitude"),
        }
    return basic


# ── A股全市场排行（新浪 Market_Center）──────────────────────────────────────
# 为什么单开这条通道：
#   1) 原来「全量」是先按页切好代码再拉行情 → 排序只能排当前页，跨页拿不到别的页数据；
#   2) 东财 push2 clist 一次能给全市场 + 服务端排序，但本机网络直连被断开（RemoteDisconnected）；
#   3) 新浪这个排行接口自带 sort/asc/page/node，一次请求就是一页，还顺带 PE/PB/市值/换手率，
#      省掉原来每页再补一次腾讯的估值请求。
# 局限：没有振幅/量比/多日涨幅字段（振幅能自己算，量比靠腾讯补当前页，多日涨幅另接口算）。
_SINA_RANK_URL = ("http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php"
                  "/Market_Center.getHQNodeData")
_SINA_COUNT_URL = ("http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php"
                   "/Market_Center.getHQNodeStockCount")
_SINA_HEADERS = {"Referer": "https://finance.sina.com.cn",
                 "User-Agent": "Mozilla/5.0 (finacal)"}

_BOARD_NODE = {
    "all": "hs_a",     # 全部 A 股
    "sh": "sh_a",      # 沪市主板
    "sz": "sz_a",      # 深市主板
    "cyb": "cyb",      # 创业板
    "kcb": "kcb",      # 科创板
    "bj": "hs_bjs",    # 北交所
}
BOARD_LABEL = {"sh": "沪主板", "sz": "深主板", "cyb": "创业板", "kcb": "科创板",
               "bj": "北交所", "sh_fund": "沪基金", "sz_fund": "深基金", "other": "其他"}

# 前端列 id（modules/market.js 的 _A_COLS key）→ 新浪 sort 字段。
# 不在表里的四列（振幅 amp / 量比 vr / 近7日 d7 / 板块 board）新浪没有对应字段，
# 由前端在「当前页」内排序，表头会标「页内」。
_SINA_SORT = {
    # code 用新浪的 code 字段（纯数字），不要用 symbol —— symbol 带 sz/sh/bj 前缀，
    # 升序会排成「北交所 → 沪市 → 深市」，看着像乱序。
    "code": "code", "name": "name", "price": "trade",
    "pct": "changepercent", "chg": "pricechange",
    "open": "open", "high": "high", "low": "low",
    "vol": "volume", "amount": "amount",
    "turn": "turnoverratio", "pe": "per",
    "mcap": "mktcap", "fmcap": "nmc", "pb": "pb",
}
# 不指定排序时的默认序：代码升序（000001 起）
_SINA_SORT_DEFAULT = ("code", 1)


def board_of(code):
    """按代码前缀判板块（新浪排行接口不带板块字段，本地推比再请求一次划算）。

    场内基金/ETF 也归进来：自选里常混着 513870 / 159920 这类，之前一律落到 other
    导致「板块」列整片「—」，看着像数据没取到。
    """
    c = str(code or "")
    if c.startswith(("688", "689")):
        return "kcb"
    if c.startswith(("300", "301")):
        return "cyb"
    if c.startswith("6"):
        return "sh"
    if c.startswith(("000", "001", "002", "003")):
        return "sz"
    if c.startswith("5"):                       # 沪市场内基金 50/51/52/56/58
        return "sh_fund"
    if c.startswith(("15", "16", "18")):        # 深市 ETF 159 / LOF 16x / 18x
        return "sz_fund"
    if c.startswith("8") or c.startswith("4") or c.startswith("92"):
        return "bj"
    return "other"


def _rank_item(d):
    """新浪排行一条 → 统一行情结构（字段名与 /api/quotes 其它分支一致）。"""
    code = str(d.get("code") or "")
    price = _to_float(d.get("trade")) or 0
    prev = _to_float(d.get("settlement")) or price
    mcap_wan = _to_float(d.get("mktcap"))       # 新浪市值单位：万元
    nmc_wan = _to_float(d.get("nmc"))
    return {
        "symbol": code,
        "name": d.get("name") or "",
        "price": price,
        "prev_close": prev,
        "open": _to_float(d.get("open")),
        "high": _to_float(d.get("high")),
        "low": _to_float(d.get("low")),
        "change_pct": _to_float(d.get("changepercent")),
        "change_amt": _to_float(d.get("pricechange")),
        "volume": _to_float(d.get("volume")),          # 股
        "amount": _to_float(d.get("amount")),          # 元
        "turnover_rate": _to_float(d.get("turnoverratio")),
        "pe": _to_float(d.get("per")),
        "pb": _to_float(d.get("pb")),
        "mkt_cap": mcap_wan * 10000 if mcap_wan is not None else None,   # 万元 → 元
        "circ_mc": nmc_wan * 10000 if nmc_wan is not None else None,
        "quote_time": d.get("ticktime") or "",
        "board": board_of(code),
        "source": "sina_rank",
    }


def fetch_a_stock_board_count(board="all"):
    """板块股票数（翻页用），缓存 1 小时。"""
    key = f"board_total_{board}"
    cached, _ = cache_get(key, ttl=3600)
    if cached is not None:
        return cached
    node = _BOARD_NODE.get(board, "hs_a")
    r = _rate_limited_get(_SINA_COUNT_URL, params={"node": node},
                          headers=_SINA_HEADERS, timeout=8, source="sina")
    if r is None:
        return None
    try:
        n = int((r.text or "").strip().strip('"'))
    except (TypeError, ValueError):
        return None
    cache_set(key, n)
    return n


def fetch_sina_rank(board="all", page=1, num=50, sort="changepercent", asc=0):
    """新浪全市场排行：服务端排序 + 分页 + 板块过滤。

    Args:
        board (str): all/sh/sz/cyb/kcb/bj。
        page (int): 页码，从 1 开始。
        num (int): 每页条数（新浪上限 100）。
        sort (str): 新浪 sort 字段，见 _SINA_SORT 的 value。
        asc (int): 0=降序（大在前），1=升序。

    Returns:
        dict | None: {items, page, page_size, total, board}；失败返回 None。
    """
    if requests is None:
        return None
    node = _BOARD_NODE.get(board, "hs_a")
    if sort not in _SINA_SORT.values():
        sort = "symbol"
    try:
        page = max(1, int(page))
        num = min(max(1, int(num)), 100)
    except (TypeError, ValueError):
        page, num = 1, 50
    params = {"page": page, "num": num, "sort": sort,
              "asc": 0 if int(asc or 0) in (0, -1) else 1,
              "node": node, "symbol": "", "_s_r_a": "page"}
    r = _rate_limited_get(_SINA_RANK_URL, params=params, headers=_SINA_HEADERS,
                          timeout=10, source="sina")
    if r is None:
        return None
    try:
        text = r.content.decode("gbk", errors="ignore")
    except Exception:
        text = getattr(r, "text", "") or ""
    text = text.strip()
    if not text.startswith("["):
        return None
    try:
        raw = json.loads(text)
    except Exception as e:
        print(f"[sina rank] json decode failed: {e}")
        return None
    items = [_rank_item(d) for d in raw if _to_float(d.get("trade"))]
    return {
        "items": items,
        "page": page,
        "page_size": num,
        "total": fetch_a_stock_board_count(board),
        "board": board,
        "sort": sort,
        "asc": params["asc"],
    }


def enrich_vol_ratio(items):
    """量比只有腾讯有，且只能逐只补 —— 只补当前页这一批（1 次请求），不做全市场。"""
    if not items or requests is None:
        return
    try:
        codes = [str(it.get("symbol")) for it in items if it.get("symbol")]
        if not codes:
            return
        basic = fetch_tencent_quotes(codes)
        for it in items:
            b = basic.get(str(it.get("symbol")))
            if b and b.get("vol_ratio") is not None:
                it["vol_ratio"] = b.get("vol_ratio")
    except Exception as e:
        print(f"[rank vol_ratio] {e}")


# 近 N 日涨幅：逐只拉前复权日 K（腾讯 qfq，0.3s/只，16 路并发），当日缓存。
# 全市场 5000+ 只算不起，只按「当前页可见的 50 只」惰性算，翻页回来命中缓存。
# 注意主机名：老的 web.ifzq.gtimg.cn 现在会 302 到 waf.tencent.com 拦截页（HTTP 走 302、
# HTTPS 走 WAF 脚本），拿到的不是 JSON；proxy.finance.qq.com/ifzqgtimg/... 这条还通，
# 返回结构和 qfqday 字段完全一样。
_RANGE_CACHE = {}
_RANGE_LOCK = threading.Lock()
_RANGE_FAIL_TTL = 600          # 失败结果只压 10 分钟，别把「暂时拉不到」锁一整天
_TENCENT_KLINE_URL = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
_TENCENT_KLINE_HEADERS = {"User-Agent": "Mozilla/5.0 (finacal)", "Referer": "https://gu.qq.com/"}


def _tencent_kline_prefix(code):
    """代码 → 腾讯行情前缀。北交所要先判：920xxx 会被「9 开头 = 沪B」那条误吃。"""
    c = str(code)
    if c.startswith(("92", "43", "83", "87", "88", "8", "4")):
        return "bj" + c
    if c.startswith(("6", "5", "9", "11", "13")):
        return "sh" + c
    return "sz" + c


def _range_one(code, days):
    """单只近 days 个交易日涨幅（前复权收盘），失败返回 None。"""
    sym = _tencent_kline_prefix(code)
    params = {"param": f"{sym},day,,,{int(days) + 1},qfq"}
    r = _rate_limited_get(_TENCENT_KLINE_URL, params=params,
                          headers=_TENCENT_KLINE_HEADERS, timeout=8, source="tencent")
    if r is None:
        return None
    try:
        data = json.loads(r.content.decode("utf-8", errors="ignore"))
    except Exception:
        return None
    node = ((data or {}).get("data") or {}).get(sym) or {}
    rows = node.get("qfqday") or node.get("day") or []
    if len(rows) < 2:
        return None
    try:
        first = float(rows[0][2])      # [date, open, close, high, low, volume]
        last = float(rows[-1][2])
    except (TypeError, ValueError, IndexError):
        return None
    if first <= 0:
        return None
    return round((last - first) / first * 100, 2)


def fetch_range_change(codes, days=7):
    """批量算近 N 日涨幅。

    Returns:
        dict[str, float|None]: {code: 涨幅%}；失败/数据不足的值为 None。
    """
    out = {}
    todo = []
    today = time.strftime("%Y-%m-%d")
    now_ts = time.time()
    with _RANGE_LOCK:
        for c in codes or []:
            c = str(c or "").strip()
            if not c:
                continue
            hit = _RANGE_CACHE.get((c, days))
            if hit and hit[0] == today:
                # 成功的值锁到当天收盘；失败（None）只压 10 分钟，过点就重试，
                # 免得一次网络抖动就把这一列空一整天
                if hit[2] is not None or (now_ts - hit[1]) < _RANGE_FAIL_TTL:
                    out[c] = hit[2]
                    continue
            todo.append(c)
    if todo:
        try:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=16) as ex:
                res = list(ex.map(lambda c: _range_one(c, days), todo))
            with _RANGE_LOCK:
                for c, v in zip(todo, res):
                    _RANGE_CACHE[(c, days)] = (today, time.time(), v)
                    out[c] = v
        except Exception as e:
            print(f"[range{days}] {e}")
            for c in todo:
                out.setdefault(c, None)
    return out



_BARS_CACHE = {}
_BARS_LOCK = threading.Lock()
_BARS_TTL = 300                 # 日线 5 分钟缓存：盘中当日那根会变，但卡片小图不需要秒级
_BARS_FAIL_TTL = 60             # 失败只压 1 分钟，网络抖一下不至于整屏空白一整天


def _bars_one(code, days):
    """腾讯前复权日线 → [{date, open, close, low, high}]，失败返回 None。

    与 _range_one 共用同一个腾讯接口（web.ifzq 那条被 WAF 拦了，只能用 proxy.finance）。
    行格式 [date, open, close, high, low, volume]。
    """
    sym = _tencent_kline_prefix(code)
    params = {"param": f"{sym},day,,,{int(days)},qfq"}
    r = _rate_limited_get(_TENCENT_KLINE_URL, params=params,
                          headers=_TENCENT_KLINE_HEADERS, timeout=8, source="tencent")
    if r is None:
        return None
    try:
        data = json.loads(r.content.decode("utf-8", errors="ignore"))
    except Exception:
        return None
    node = ((data or {}).get("data") or {}).get(sym) or {}
    rows = node.get("qfqday") or node.get("day") or []
    out = []
    for row in rows:
        try:
            out.append({"date": str(row[0]), "open": float(row[1]), "close": float(row[2]),
                        "high": float(row[3]), "low": float(row[4])})
        except (TypeError, ValueError, IndexError):
            continue
    return out or None


def fetch_bars_batch(codes, days=30):
    """批量取日线（给卡片小 K 图用，一次一整屏）。

    卡片模式一屏 30~50 只，逐只打 /api/kline 就是 50 次上游请求；
    这里 8 路并发 + 内存缓存，一次请求就能把整屏小图喂上。

    Returns:
        dict[str, list[dict]|None]: {code: [{date,open,close,low,high}, ...]}，失败为 None。
    """
    try:
        days = max(2, min(int(days or 30), 60))
    except (TypeError, ValueError):
        days = 30
    out, todo, now_ts = {}, [], time.time()
    with _BARS_LOCK:
        for c in (codes or [])[:60]:
            c = str(c or "").strip()
            if not c:
                continue
            hit = _BARS_CACHE.get((c, days))
            if hit:
                ttl = _BARS_TTL if hit[0] else _BARS_FAIL_TTL
                if now_ts - hit[1] < ttl:
                    out[c] = hit[0]
                    continue
            todo.append(c)
    if todo:
        try:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=24) as ex:
                res = list(ex.map(lambda c: _bars_one(c, days), todo))
            with _BARS_LOCK:
                for c, v in zip(todo, res):
                    _BARS_CACHE[(c, days)] = (v, time.time())
                    out[c] = v
        except Exception as e:
            print(f"[bars] {e}")
            for c in todo:
                out.setdefault(c, None)
    return out


# ── 行业 / 板块 / 地域（表格「行业」「板块」列）────────────────────────────
# 「板块」列原来只有交易所板块（沪/深/创/科/北），而自选那条链路连这个都缺值。
#
# 数据源：东财**数据中心** RPT_F10_BASIC_ORGINFO。一次 filter in (...) 就能拿一页 50 只，
# 顺带给三样东西：
#   EM2016       三级行业「电子设备-消费电子设备-消费电子设备」
#   SECURITY_TYPE 「上交所主板A股」/「深交所创业板A股」/「北京证券交易所A股」← 板块
#   PROVINCE      「广东」← 地域板块
# 为什么不走东财行情口子（push2 / push2delay 的 api/qt/clist、ulist.np）：那两个批量口子
# 对本机一律 RemoteDisconnected（镜像 82.push2 也试过），只有单只 api/qt/stock/get 通，
# 5000+ 只逐只拉不现实（6 并发 50 只要 20s，还零星失败）。
# 为什么不走新浪行业分类：只覆盖 3000 只，且分类陈旧（藏格矿业归「商业百货」）。
_EM_DC_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_EM_DC_HEADERS = {"User-Agent": "Mozilla/5.0 (finacal)",
                  "Referer": "https://data.eastmoney.com/"}
_SEC_COLS = "SECURITY_CODE,EM2016,INDUSTRYCSRC1,SECURITY_TYPE,PROVINCE"
_SECTOR_CACHE = {}          # code -> ({"ind","ind_full","board","region"}, 写入时间)
_SECTOR_LOCK = threading.Lock()
_SECTOR_TTL = 7 * 86400     # 行业/板块归属基本不动，缓存一周
_SECTOR_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "data", "sector_map.json")


def _load_sector_file():
    """启动时把落盘的行业表读进内存，省掉重复请求。"""
    try:
        with open(_SECTOR_FILE, encoding="utf-8") as f:
            d = json.load(f)
        m = d.get("map") or {}
        ts = float(d.get("ts") or 0)
        if isinstance(m, dict) and m:
            with _SECTOR_LOCK:
                for k, v in m.items():
                    if isinstance(v, dict):
                        _SECTOR_CACHE[str(k)] = (v, ts)
    except Exception:
        pass


def _save_sector_file():
    try:
        os.makedirs(os.path.dirname(_SECTOR_FILE), exist_ok=True)
        with _SECTOR_LOCK:
            snap = {k: v[0] for k, v in _SECTOR_CACHE.items()}
            ts = max([v[1] for v in _SECTOR_CACHE.values()] or [time.time()])
        tmp = _SECTOR_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"ts": ts, "map": snap}, f, ensure_ascii=False)
        os.replace(tmp, _SECTOR_FILE)
    except Exception as e:
        print(f"[sector] 落盘失败: {e}")


def _board_of_security_type(t):
    """东财 SECURITY_TYPE → 本地板块 id（与 board_of 同一套取值）。"""
    s = str(t or "")
    if "科创" in s:
        return "kcb"
    if "创业" in s:
        return "cyb"
    if "北京" in s or "北交" in s:
        return "bj"
    if "上海" in s or "上交所" in s:
        return "sh"
    if "深圳" in s or "深交所" in s:
        return "sz"
    return "other"


def _sector_one(codes):
    """一批（≤50）代码 → {code: {...}}。一只都没查到时返回空 dict。"""
    if requests is None or not codes:
        return {}
    flt = "(SECURITY_CODE in (%s))" % ",".join('"%s"' % str(c) for c in codes)
    params = {"reportName": "RPT_F10_BASIC_ORGINFO", "columns": _SEC_COLS,
              "filter": flt, "pageNumber": 1, "pageSize": max(50, len(codes))}
    r = _rate_limited_get(_EM_DC_URL, params=params, headers=_EM_DC_HEADERS,
                          timeout=15, source="eastmoney")
    if r is None:
        return {}
    try:
        j = json.loads(r.content.decode("utf-8", errors="ignore"))
    except Exception:
        return {}
    rows = ((j or {}).get("result") or {}).get("data") or []
    out = {}
    for it in rows:
        code = str(it.get("SECURITY_CODE") or "").strip()
        if not code:
            continue
        full = str(it.get("EM2016") or "").strip()
        parts = [x for x in full.split("-") if x.strip()]
        out[code] = {
            # 列表里放二级行业（「消费电子设备」「银行」），完整三级放 tooltip
            "ind": (parts[1] if len(parts) >= 2 else (parts[0] if parts else "")).strip(),
            "ind_full": full,
            "board": _board_of_security_type(it.get("SECURITY_TYPE")),
            "region": str(it.get("PROVINCE") or "").strip(),
            "ftype": "",          # 股票没有基金类型（表里「性质」列 T+0/T+1 靠它判）
        }
    return out


_load_sector_file()


# ── 场内基金 / ETF 的「行业」 ──────────────────────────────────────────────
# F10 基础资料（RPT_F10_BASIC_ORGINFO）只覆盖股票，513870 这类 ETF 一条都查不到，
# 「行业」列就空着。基金有更合适的东西可填：**它跟踪的指数**。
# 天天基金的基本信息接口给 FTYPE（「指数型-海外股票」）和 INDEXNAME（「纳斯达克100指数」）：
#   513870 → 纳斯达克100 / 159920 → 恒生 / 159320 → 恒生A股电网设备 / 513170 → 恒生中国央企
# 列表里放去掉「指数」二字的 INDEXNAME（指数基金看的就是这个），tooltip 放 FTYPE + 完整指数名。
# 只对基金代码段（5/15/16/18）发请求 —— 000001 这种和「华夏成长混合」撞码，绝不能拿股票代码去查。
_FUND_INFO_URL = "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNNBasicInformation"
_FUND_HEADERS = {"User-Agent": "Mozilla/5.0 (finacal)"}


def _is_fund_code(code):
    c = str(code or "")
    return c.startswith(("5", "15", "16", "18"))


def _fund_sector_one(code):
    """一只场内基金 → {"ind","ind_full","board","region"}；查不到返回 {}。"""
    if requests is None or not _is_fund_code(code):
        return {}
    params = {"FCODE": code, "deviceid": "1", "plat": "Android",
              "product": "EFund", "version": "6.6.6"}
    r = _rate_limited_get(_FUND_INFO_URL, params=params, headers=_FUND_HEADERS,
                          timeout=10, source="eastmoney")
    if r is None:
        return {}
    try:
        d = (json.loads(r.content.decode("utf-8", errors="ignore")) or {}).get("Datas") or {}
    except Exception:
        return {}
    if not d.get("FCODE"):
        return {}
    idx = str(d.get("INDEXNAME") or "").strip()
    ftype = str(d.get("FTYPE") or "").strip()
    if idx in ("--", "-"):
        idx = ""
    ind = ""
    if idx:
        ind = idx[:-2] if (idx.endswith("指数") and len(idx) > 2) else idx
    elif ftype:                                  # 主动型基金没有跟踪指数，退到类型后缀
        ind = ftype.split("-")[-1].strip()
    if not ind:
        # 确实是这只基金但没有类型/跟踪指数（货币、老 QDII 之类）→ 记一条空值，
        # 免得每次翻页都重查；前端照样显示「—」，不编内容。
        return {"ind": "", "ind_full": ftype, "board": board_of(code), "region": ""}
    full = f"{ftype} · 跟踪 {idx}" if idx else ftype
    return {"ind": ind, "ind_full": full.strip(" ·"),
            "board": board_of(code), "region": "", "ftype": ftype}


def _fund_sectors(codes, workers=6):
    """并发补一批基金的行业（自选里通常就几只 ETF）。"""
    todo = [c for c in (codes or []) if _is_fund_code(c)]
    if not todo:
        return {}
    from concurrent.futures import ThreadPoolExecutor
    out = {}
    with ThreadPoolExecutor(max_workers=min(workers, len(todo))) as ex:
        for c, v in zip(todo, ex.map(_fund_sector_one, todo)):
            if v:
                out[c] = v
    return out


def fetch_stock_sectors(codes):
    """批量取行业 / 板块 / 地域（表格「行业」列 + 板块列兜底）。

    Args:
        codes (list[str]): 股票代码，一次最多 200 个（内部 50 个一批，缓存命中就不发请求）。

    Returns:
        dict[str, dict]: {code: {"ind", "ind_full", "board", "region"}}。
        股票走东财 F10（三级行业）；基金/ETF 走天天基金（跟踪指数 / 基金类型，
        「ind」可能是空串表示该基金没有可填的类型，前端显示「—」）。
    """
    def _fresh(code):
        with _SECTOR_LOCK:
            hit = _SECTOR_CACHE.get(code)
        # 「ftype」是后加的字段：老缓存（落盘文件里没有这个 key）直接当过期，
        # 否则「性质」列会整整一周拿不到 T+0/T+1 的依据。
        if hit and (time.time() - hit[1]) < _SECTOR_TTL and "ftype" in (hit[0] or {}):
            return hit[0]
        return None

    out, todo = {}, []
    for c in (codes or [])[:200]:
        c = str(c or "").strip()
        if not c:
            continue
        v = _fresh(c)
        if v:
            out[c] = v
        else:
            todo.append(c)
    dirty = False
    for i in range(0, len(todo), 50):
        got = _sector_one(todo[i:i + 50])
        if not got:
            continue
        now = time.time()
        with _SECTOR_LOCK:
            for c, v in got.items():
                _SECTOR_CACHE[c] = (v, now)
        out.update(got)
        dirty = True
    # F10 只覆盖股票：剩下的基金代码再问一次天天基金，填「跟踪指数 / 基金类型」。
    # 一次只补还没拿到的，且只在有基金代码时才发请求（全量 A 股那块根本不会进来）。
    rest = [c for c in todo if c not in out and _is_fund_code(c)]
    if rest:
        got = _fund_sectors(rest)
        if got:
            now = time.time()
            with _SECTOR_LOCK:
                for c, v in got.items():
                    _SECTOR_CACHE[c] = (v, now)
            out.update(got)
            dirty = True
    if dirty:
        _save_sector_file()
    return out


def _fetch_sina_misc(symbols):
    """拉取非A股 Sina 行情（美股 gb_xxx / 贵金属 hf_xxx 等）。

    Args:
        symbols (list[str]): Sina 原始代码列表，如 ['gb_aapl', 'hf_GC']。

    Returns:
        list[dict]: 标准行情字典列表；失败返回空列表。
    """
    if requests is None or not symbols:
        return []
    import re
    url = "https://hq.sinajs.cn/list=" + ",".join(symbols)
    headers = {"Referer": "https://finance.sina.com.cn",
               "User-Agent": "Mozilla/5.0 (finacal)"}
    r = _rate_limited_get(url, headers=headers, timeout=10, source="sina-misc")
    if r is None:
        print("[sina misc] failed")
        return []
    text = r.content.decode("gbk", errors="ignore")

    # gb_aapl 格式: name,price,change_pct,datetime,...
    pat_gb = re.compile(r'var hq_str_(gb_\w+)="([^"]*)"')
    # hf_GC 格式: price,,bid,ask,high,low,time,...,name,0
    pat_hf = re.compile(r'var hq_str_(hf_\w+)="([^"]*)"')
    results = []
    for line in text.split("\n"):
        line = line.strip()
        m = pat_gb.match(line) or pat_hf.match(line)
        if not m:
            continue
        qid, payload = m.groups()
        if not payload:
            continue
        parts = payload.split(",")
        try:
            if qid.startswith("gb_"):
                # gb_ fields: name,price,change_pct,datetime,change_amt,...
                name = parts[0]
                price = float(parts[1] or 0)
                change_pct = float(parts[2] or 0)
                if price == 0:
                    continue
                prev = round(price / (1 + change_pct / 100), 4) if change_pct != -100 else price
                high = float(parts[6] or 0)
                low = float(parts[7] or 0)
                op = float(parts[5] or 0)
                vol = float(parts[10] or 0) if len(parts) > 10 else 0
                symbol = qid  # keep full qid as symbol for UI display
            else:
                # hf_ fields: price,,bid,ask,high,low,time,prev_close,...,name,0
                price = float(parts[0] or 0)
                if price == 0:
                    continue
                high = float(parts[4] or 0)
                low = float(parts[5] or 0)
                prev = float(parts[7] or 0) if len(parts) > 7 else price
                op = prev
                vol = 0
                change_pct = round((price - prev) / prev * 100 if prev else 0, 3)
                name = parts[13] if len(parts) > 13 else qid
                symbol = qid
        except (ValueError, TypeError, IndexError):
            continue
        results.append({
            "symbol": symbol, "name": name,
            "price": price, "change_pct": change_pct,
            "volume": vol, "high": high, "low": low,
            "open": op, "prev_close": prev,
            "rsi14": 50.0, "signal": "hold",
        })
    return results


def fetch_sina_kline(symbol, days=30):
    """从新浪获取 A 股日K线（覆盖 zzshare 没收录的 ETF / 可转债等）。

    Args:
        symbol (str): A 股代码，或带前缀的代码（如 sh000001 指数）。
        days (int): 需要的 K 线根数，默认 30。

    Returns:
        list[dict]: K 线列表；失败返回空列表。
    """
    if requests is None:
        return []
    url = "https://quotes.sina.cn/cn/api/jsonp_v2.php/var_kl=/CN_MarketDataService.getKLineData"
    # 已带前缀（如 sh000001）直接用，否则自动加 A 股前缀
    sina_sym = symbol if symbol.startswith(("sh", "sz", "bj", "hk", "s_")) else _sina_prefix(symbol)
    params = {"symbol": sina_sym, "scale": 240, "ma": "no", "datalen": int(days)}
    headers = {"Referer": "https://finance.sina.com.cn", "User-Agent": "Mozilla/5.0 (finacal)"}
    try:
        r = requests.get(url, params=params, headers=headers, timeout=8)
        text = r.text or ""
        i, j = text.find("("), text.rfind(")")
        if i < 0 or j < 0:
            return []
        import json as _json
        arr = _json.loads(text[i + 1:j])
    except Exception as e:
        print(f"[sina-kline] {symbol} failed: {e}")
        return []
    if not isinstance(arr, list):
        # 新浪对部分 symbol 返回 null（如 var_kl=(null)），json 解析为 None
        return []
    records = []
    for it in arr[-days:]:
        try:
            records.append({
                "date": it.get("day", ""),
                "open": float(it.get("open", 0)),
                "close": float(it.get("close", 0)),
                "high": float(it.get("high", 0)),
                "low": float(it.get("low", 0)),
                "volume": float(it.get("volume", 0)),
            })
        except (TypeError, ValueError):
            continue
    return records


def fetch_sina_moneyflow(symbol):
    """拉取 A股 当日主力资金流向。

    Args:
        symbol (str): A 股代码。

    Returns:
        dict | None: {netamount, r0x_ratio, r0_in, r0_out}；失败返回 None。
    """
    if requests is None:
        return None
    try:
        qid = _sina_prefix(symbol)
        url = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
               "MoneyFlow.ssi_ssfx_flzjtj?daima=" + qid)
        r = requests.get(url, timeout=5,
                         headers={"Referer": "https://finance.sina.com.cn",
                                  "User-Agent": "Mozilla/5.0 (finacal)"})
        if r.status_code != 200 or not r.text.strip().startswith("{"):
            return None
        import json
        data = json.loads(r.text)
        if not isinstance(data, dict):
            return None

        def _f(k):
            try:
                return float(data.get(k, 0) or 0)
            except Exception:
                return 0.0

        return {"netamount": _f("netamount"), "r0x_ratio": _f("r0x_ratio"),
                "r0_in": _f("r0_in"), "r0_out": _f("r0_out")}
    except Exception:
        return None


def fetch_sina_indices():
    """从新浪批量获取大盘指数行情。

    Returns:
        list[dict] | None: [{symbol, name, price, change_pct}]；失败返回 None。
    """
    if requests is None:
        return None
    import re
    INDEX_QIDS = [
        ("sh000001", "000001", "上证指数"),
        ("sz399001", "399001", "深证成指"),
        ("sz399006", "399006", "创业板指"),
        ("hkHSI", "HSI", "恒生指数"),
    ]
    url = "http://hq.sinajs.cn/list=" + ",".join(q for q, _, _ in INDEX_QIDS)
    headers = {"Referer": "https://finance.sina.com.cn",
               "User-Agent": "Mozilla/5.0 (finacal)"}
    r = _rate_limited_get(url, headers=headers, timeout=8, source="sina-indices")
    if r is None:
        print("[sina-indices] failed")
        return None
    text = r.content.decode("gbk", errors="ignore")
    payload = {}
    for line in text.split("\n"):
        m = re.match(r'var hq_str_(\w+)="([^"]*)"', line.strip())
        if m:
            payload[m.group(1)] = m.group(2).split(",")
    results = []
    for qid, sym, name in INDEX_QIDS:
        parts = payload.get(qid)
        if not parts:
            results.append({"symbol": sym, "name": name, "price": 0, "change_pct": 0})
            continue
        try:
            if qid.startswith(("sh", "sz")):
                price, prev = float(parts[3] or 0), float(parts[2] or 0)
            else:
                price, prev = float(parts[6] or 0), float(parts[3] or 0)
        except (ValueError, TypeError, IndexError):
            results.append({"symbol": sym, "name": name, "price": 0, "change_pct": 0})
            continue
        if prev == 0:
            prev = price
        results.append({
            "symbol": sym, "name": name,
            "price": round(price, 4),
            "change_pct": round((price - prev) / prev * 100 if prev else 0, 3),
        })
    return results


# ── 指数 / 行情聚合 ───────────────────────────────────────────────────────────
def get_indices():
    """获取大盘指数行情（5s 缓存，API 故障保留最多 10 分钟旧数据）。

    优先 Sina，失败回退东方财富。

    Returns:
        list[dict]: [{symbol, name, price, change_pct}]
    """
    cached, is_stale = cache_get('indices', ttl=5, stale_ttl=600)
    if not is_stale and cached is not None:
        return cached
    stale_data = cached
    FALLBACK = [
        {"symbol": "000001", "name": "上证指数", "price": 0, "change_pct": 0},
        {"symbol": "399001", "name": "深证成指", "price": 0, "change_pct": 0},
        {"symbol": "399006", "name": "创业板指", "price": 0, "change_pct": 0},
        {"symbol": "HSI",    "name": "恒生指数", "price": 0, "change_pct": 0},
    ]
    sina_res = fetch_sina_indices()
    if sina_res and any(r.get("price", 0) > 0 for r in sina_res):
        cache_set('indices', sina_res)
        return sina_res
    data = fetch_eastmoney(
        "http://push2.eastmoney.com/api/qt/clist/get",
        {"pn": 1, "pz": 100, "po": 1, "np": 1, "fltt": 2, "invt": 2, "fid": "f12",
         "fs": "m:1+t:2,m:0+t:5", "fields": "f12,f14,f2,f3,f4,f5,f6,f15,f16,f17,f18"},
    )
    if not data:
        # 东财失败时回退腾讯（A 股三大指数；HSI 腾讯前缀 szHSI 可能取不到，price 兜底为 0）
        tencent_map = fetch_tencent_quotes(['000001', '399001', '399006'])
        if tencent_map:
            results = []
            for sym, name in [("000001", "上证指数"), ("399001", "深证成指"), ("399006", "创业板指")]:
                q = tencent_map.get(sym)
                results.append({"symbol": sym, "name": name,
                                "price": q["price"] if q else 0,
                                "change_pct": q.get("change_pct", 0) if q else 0})
            hsi = tencent_map.get("HSI")
            results.append({"symbol": "HSI", "name": "恒生指数",
                            "price": hsi["price"] if hsi else 0,
                            "change_pct": hsi.get("change_pct", 0) if hsi else 0})
            cache_set('indices', results)
            return results
        return stale_data if stale_data is not None else (sina_res or FALLBACK)
    raw = data.get("data", {}).get("diff", {})
    item_list = list(raw.values()) if isinstance(raw, dict) else (raw or [])
    results = []
    for idx in [{"symbol": "000001", "name": "上证指数"}, {"symbol": "399001", "name": "深证成指"},
                {"symbol": "399006", "name": "创业板指"}, {"symbol": "HSI", "name": "恒生指数"}]:
        matched = next((item for item in item_list if item.get("f12") == idx["symbol"]), None)
        if matched:
            results.append({"symbol": idx["symbol"], "name": idx["name"],
                             "price": float(matched.get("f2", 0)),
                             "change_pct": float(matched.get("f3", 0))})
        else:
            results.append({"symbol": idx["symbol"], "name": idx["name"], "price": 0, "change_pct": 0})
    cache_set('indices', results)
    return results


def fetch_a_share_basic() -> dict:
    """从新浪财经 vip 接口拉取沪深 A 股 PE/PB/市值/换手率（全市场约 5300+ 只）。

    数据源：``vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData``

    分页拉取（每页 ~80 行），节点 ``hs_a`` 含全部 A 股；NULL 字段返回 None。
    单位：mktcap / circ_mc 单位为"万元"，换算为"亿元"后存入。

    Returns:
        ``{symbol: {"pe": float, "pb": float, "mkt_cap": float (亿元),
        "circ_mc": float (亿元), "turnover_rate": float (%), "vol_ratio": None}}``。
        失败返回空 dict。

    Raises:
        无。网络异常被吞，并通过 record_api_call 记账。
    """
    if requests is None:
        return {}
    out: dict = {}
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Referer": "https://vip.stock.finance.sina.com.cn/",
    }
    base = (
        "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
        "Market_Center.getHQNodeData"
    )
    page = 1
    page_size = 80
    max_pages = 100  # 5300 / 80 ≈ 67 页，留余量
    while page <= max_pages:
        try:
            r = requests.get(base, params={
                "page": page, "num": page_size, "sort": "symbol",
                "asc": 1, "node": "hs_a", "_s_r_a": "page",
            }, headers=headers, timeout=15)
            record_api_call(success=r.status_code == 200)
            if r.status_code != 200:
                break
            items = r.json()
        except Exception as e:
            record_api_call(success=False)
            print(f"[basic] page={page} error: {e}")
            break
        if not items:
            break
        for it in items:
            sym = (it.get("code") or "").strip()
            if not sym:
                continue

            def _v(x):
                if x in ("", None, "-"):
                    return None
                try:
                    f = float(x)
                    return f if f != 0 or x == 0 else f
                except (TypeError, ValueError):
                    return None

            mkt = _v(it.get("mktcap"))
            cmc = _v(it.get("nmc"))
            out[sym] = {
                "pe": _v(it.get("per")),
                "pb": _v(it.get("pb")),
                # 万元 → 亿元
                "mkt_cap": round(mkt / 10000, 2) if mkt else None,
                "circ_mc": round(cmc / 10000, 2) if cmc else None,
                "turnover_rate": _v(it.get("turnoverratio")),
                # 新浪 vip 不返回量比，留 None
                "vol_ratio": None,
            }
        if len(items) < page_size:
            break
        page += 1
    return out


# 最近一次成功拿到的板块清单：clist 被东财掐断时，靠它 + ulist.np 还能取实时行情
_SECTOR_LIST_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                 "data", "sector_bk_list.json")


def _save_sector_bk_list(rows):
    try:
        payload = {"ts": time.time(),
                   "items": [{"code": r.get("symbol"), "name": r.get("name")}
                             for r in rows if r.get("symbol")]}
        os.makedirs(os.path.dirname(_SECTOR_LIST_FILE), exist_ok=True)
        tmp = _SECTOR_LIST_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, _SECTOR_LIST_FILE)
    except Exception as e:
        print(f"[sector_bk_list] save failed: {e}")


def _load_sector_bk_list():
    try:
        with open(_SECTOR_LIST_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return [it.get("code") for it in (d.get("items") or []) if it.get("code")]
    except Exception:
        return []


def _parse_industry_rows(item_list):
    rows = []
    for item in item_list or []:
        try:
            rows.append({
                "symbol": item.get("f12", ""),
                "name": item.get("f14", ""),
                "index": float(item.get("f2", 0) or 0),
                "change_pct": float(item.get("f3", 0) or 0),
                "turnover": float(item.get("f6", 0) or 0),
                "up_count": int(float(item.get("f104", 0) or 0)),
                "down_count": int(float(item.get("f105", 0) or 0)),
                "leader_symbol": item.get("f140") or "",
                "leader_name": item.get("f128") or "",
                "leader_pct": float(item.get("f136", 0) or 0),
                "source": "eastmoney_industry",
            })
        except (TypeError, ValueError):
            continue
    return rows


def _fetch_industry_rank_by_ulist(codes, top_n=100):
    """clist 不可用时的兜底：ulist.np 支持一次带几十个 secid，字段与 clist 完全一致。

    2026-11-19 晚实测：`/api/qt/clist/get`（任何 fs / http / 代理）都被服务端直接 reset
    （curl: server closed abruptly），而同一域名的 `/api/qt/ulist.np/get` 正常。
    板块清单用上一次 clist 成功时落盘的 sector_bk_list.json。
    """
    rows = []
    # ulist.np 一次可以带上百个 secid；按 40 个一批时 100 个板块要打 3 次东财，
    # 每次都被全局限流压 ≥1.05s，接口光排队就 3s+。凑成一批即可。
    for i in range(0, len(codes), 100):
        batch = codes[i:i + 100]
        data = fetch_eastmoney(
            "https://push2.eastmoney.com/api/qt/ulist.np/get",
            {
                "fltt": 2, "invt": 2,
                "secids": ",".join("90." + c for c in batch),
                "fields": "f2,f3,f4,f6,f12,f13,f14,f104,f105,f128,f136,f140,f141",
            },
            timeout=6,
        )
        if not data:
            continue
        raw = (data.get("data") or {}).get("diff") or []
        item_list = list(raw.values()) if isinstance(raw, dict) else raw
        rows.extend(_parse_industry_rows(item_list))
    rows.sort(key=lambda x: -x["change_pct"])
    return rows[:max(1, int(top_n))]


def fetch_eastmoney_industry_rank(top_n=100):
    """东财行业板块涨跌幅排名。

    Returns:
        list[dict]: {symbol, name, index, change_pct, turnover, up_count, down_count,
        leader_symbol, leader_name, leader_pct}。

    🔴 东财字段：f128 = 领涨股**名称**、f140 = 领涨股**代码**、f136 = 领涨股涨跌幅、
    f2 = 板块指数点位、f6 = 板块成交额。原先把 f140 当 leader_name 用，所以界面上
    「领涨股」一列显示的是 000889 这种代码（2026-11-18 修）。

    🔴 2026-11-19 晚起 clist 会被东财无条件断连（见 _fetch_industry_rank_by_ulist），
    所以这里变成两级：clist → ulist.np（用落盘的板块清单）。clist 成功时顺手把清单落盘，
    这样即使白天之后再也没成功过 clist，晚上也还有清单可用来走 ulist。
    """
    data = fetch_eastmoney(
        "https://push2.eastmoney.com/api/qt/clist/get",
        {
            "pn": 1, "pz": int(top_n), "po": 1, "np": 1,
            "fltt": 2, "invt": 2, "fs": "m:90+t:2",
            "fields": "f2,f3,f4,f6,f12,f13,f14,f104,f105,f128,f136,f140,f141,f207",
        },
        # 实测这条接口要么 200ms 就回、要么直接被服务端 reset（连不上时是 connect timeout），
        # 6s 足够；15s 会让 /api/hot_sectors 单次请求拖到 30s（直连 + 代理各超时一次）。
        timeout=6,
    )
    rows = []
    if data:
        raw = (data.get("data") or {}).get("diff") or []
        item_list = list(raw.values()) if isinstance(raw, dict) else raw
        rows = _parse_industry_rows(item_list)
    if rows:
        if len(rows) > 20:          # 只有完整榜单才值得当清单用
            _save_sector_bk_list(rows)
        rows.sort(key=lambda x: -x["change_pct"])
        return rows

    codes = _load_sector_bk_list()
    if codes:
        print(f"[industry_rank] clist 空，改用 ulist.np 兜底（{len(codes)} 个板块）")
        return _fetch_industry_rank_by_ulist(codes, top_n)
    return []


def get_kline(symbol, days=30):
    """获取日K线数据（A 股优先 zzshare → Sina → 东方财富）。

    Args:
        symbol (str): 股票代码。
        days (int): 需要的 K 线根数，默认 30。

    Returns:
        list[dict]: K 线列表；失败返回空列表。
    """
    from datetime import datetime, timedelta
    sym = (symbol or "").strip()
    # 贵金属（hf_ 国际盘 / nf_ 国内连续 / Au9999 上金所现货 / RATIO 金银比 /
    #         *-jcj 各家银行积存金）：见 core/gold_service
    if (sym.startswith(("hf_", "nf_"))
            or sym in ("Au9999", "Au99.99", "Au99.95", "Au100g", "AUTD", "RATIO")
            or sym.endswith("-jcj")):
        try:
            from core import gold_service
            return gold_service.get_kline(sym, days)
        except Exception as e:
            print(f"[kline 贵金属] {e}")
            return []
    # 指数: 带 sh/sz/hk 前缀，或以 s_ 开头（新浪指数写法）
    is_index = sym.startswith(("sh0000", "sh000", "sz399", "sz398", "hkHSI", "hkHK", "s_sh", "s_sz"))
    if is_index:
        return fetch_sina_kline(sym, days)
    is_a = sym[:1].isdigit() and sym.startswith(("6", "5", "0", "3", "1", "9", "4", "8"))
    records = []
    if is_a:
        records = fetch_zzshare_kline(sym, days)
        if records:
            return records
        records = fetch_sina_kline(sym, days)
        if records:
            return records
    elif _looks_like_us(sym.upper()):
        # 美股裸代码：走 core/us_market（库内优先，缺数据实时回补入库）
        try:
            from core import us_market
            conn_us = us_market.open_db()
            try:
                bars, _src = us_market.get_kline(conn_us, sym.upper(), days=days)
            finally:
                conn_us.close()
            if bars:
                return bars
        except Exception as e:
            print(f"[kline 美股] {e}")
        return []
    secid = (f"1.{sym}" if sym.startswith(("6", "5", "9", "11", "13")) else f"0.{sym}") if is_a else f"128.{sym}"
    beg = (datetime.now() - timedelta(days=int(days * 1.5))).strftime("%Y%m%d")
    data = fetch_eastmoney(
        "http://push2his.eastmoney.com/api/qt/stock/kline/get",
        {"secid": secid, "fields1": "f1,f2,f3,f4,f5,f6",
         "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
         "klt": 101, "fqt": 0, "beg": beg, "end": "20500101",
         "ut": "fa5fd1943c7b386f172d6893dbfba10b"},
    )
    if not data:
        return []
    inner = data.get("data") or {}
    klines = inner.get("klines", []) if isinstance(inner, dict) else []
    for line in klines[-days:]:
        parts = line.split(",")
        if len(parts) < 6:
            continue
        records.append({"date": parts[0], "open": float(parts[1]), "close": float(parts[2]),
                         "high": float(parts[3]), "low": float(parts[4]), "volume": float(parts[5])})
    return records


def fetch_quote_rows(symbols, tencent_enrich=True):
    """按代码批量取「A 股行情表一整行」需要的全部字段（新浪主通道 + 腾讯补估值）。

    自选/东财自选、今日涨停板、红利股三处都靠它：只有把行补成同一个形状，
    前端才能拿同一份列定义（`_A_COLS`）渲染，不会各写一套字段、各缺一半。

    Args:
        symbols (list[str]): A 股代码列表。
        tencent_enrich (bool): 是否再用腾讯补金额/市盈率/换手/量比/振幅/市值/市净率。

    Returns:
        dict[str, dict]: {symbol: 行情行}；两只通道都失败返回空 dict。
    """
    if not symbols:
        return {}
    quote_map = fetch_sina_quotes(symbols)
    if not quote_map:
        # 新浪失败时回退腾讯（腾讯接口在该网络更稳定，可返回实时价/涨跌）
        quote_map = fetch_tencent_quotes(symbols)
    if not quote_map:
        return {}
    # 腾讯兜底数据补齐展示字段（前端 buildQuoteRow 依赖）
    for sym, q in quote_map.items():
        q.setdefault("rsi14", 50.0)
        q.setdefault("signal", "hold")
        q.setdefault("volume", 0)
        # 新浪批量行情不带板块，全量那条通道才有 —— 自选/东财自选不补就是整列「—」
        if not q.get("board"):
            q["board"] = board_of(sym)
    if not tencent_enrich:
        return quote_map
    # 新浪行情缺金额/估值 → 按代码批量补腾讯字段（金额/市盈率/换手率/量比…
    # ~80 只/请求，页大小 500 时最多 7 次请求，5s 缓存可承受）
    src = next(iter(quote_map.values())).get("source")
    if src != "tencent":
        try:
            basic = fetch_tencent_quotes(list(quote_map.keys()))
            for sym, b in basic.items():
                q = quote_map.get(sym)
                if not q:
                    continue
                q["amount"] = b.get("turnover")
                q["pe"] = b.get("pe")
                q["turnover_rate"] = b.get("turnover_rate")
                q["vol_ratio"] = b.get("vol_ratio")
                # 表格专业档（17 列）要用：振幅 / 总市值 / 流通市值 / 市净率 / 涨跌停价
                q["amplitude"] = b.get("amplitude")
                q["mkt_cap"] = b.get("mkt_cap")
                q["circ_mc"] = b.get("circ_mc")
                q["pb"] = b.get("pb")
                q["limit_up"] = b.get("limit_up")
                q["limit_down"] = b.get("limit_down")
                if q.get("name") in (None, "") and b.get("name"):
                    q["name"] = b.get("name")
        except Exception as e:
            print(f"[quotes] tencent enrich failed: {e}")
    return quote_map


def _quote_ttl(market):
    """行情缓存新鲜期：交易时段 5s，休市放宽到 120s。

    原来固定 5s：周末/夜间每切一次 tab、每开一次自选，都会重新打上游，
    而东财通道全局限流 ≥1.05s/次，页面就一直在等。休市时价格本来不动。
    """
    from datetime import datetime
    now = datetime.now()
    if now.weekday() >= 5:          # 周末三地都休市
        return 120
    hm = now.hour * 60 + now.minute
    if market == "A股" and not (9 * 60 + 10 <= hm <= 15 * 60 + 10):
        return 120
    if market == "港股" and not (9 * 60 + 10 <= hm <= 16 * 60 + 30):
        return 120
    return 5


def get_stock_quotes(get_db, market="A股", scope="watchlist", page=1, page_size=100,
                     sort="", order="desc", board="all", codes=""):
    """获取指定市场实时行情（5s 缓存，API 故障保留最多 10 分钟旧数据）。

    A 股「全量」走新浪排行通道（服务端排序 + 分页 + 板块），自选走 Sina 批量接口，
    其他市场走东方财富。

    Args:
        get_db (callable): DB 连接工厂，用于读取自选股 / stock_names 表。
        market (str): 市场名称，默认 "A股"。
        scope (str): "watchlist"（自选）| "all"（全量）| "emwatch"（东财自选）。
        page (int): 页码，默认 1。
        page_size (int): 每页条数，默认 100，上限 500（排行通道内部再压到 100）。
        sort (str): 排序字段（前端列 id，如 changepercent / amount / per / mktcap）。
        order (str): "desc"（默认）| "asc"。
        board (str): 板块 all/sh/sz/cyb/kcb/bj（仅 scope=all 有效）。
        codes (str): 逗号分隔的代码列表，仅 scope="codes" 用 —— 前端搜索命中
                     「列表里有、行情还没加载」的行时，补这一小批的整行行情。

    Returns:
        dict | list: A 股返回 {items, page, page_size, total, scope, sort, order, board}；
                     其他市场返回 list；失败返回旧缓存或空。
    """
    try:
        page = max(1, int(page or 1))
        page_size = min(max(1, int(page_size or 100)), 500)
    except Exception:
        page, page_size = 1, 100
    scope = scope if scope in ("watchlist", "all", "emwatch", "codes") else "watchlist"
    sort = (sort or "").strip()
    order = "asc" if str(order or "").lower() == "asc" else "desc"
    board = board if board in _BOARD_NODE else "all"
    # 代码清一遍再进缓存键：只留数字和逗号，避免脏字符撑爆键名
    _codes = ",".join(c.strip() for c in str(codes or "").split(",")
                      if c.strip().isdigit())[:400]
    cache_key = f'quotes_{market}_{scope}_{board}_{sort}_{order}_{page}_{page_size}'
    if scope == "codes":
        cache_key += f'_{_codes}'
    cached, is_stale = cache_get(cache_key, ttl=_quote_ttl(market), stale_ttl=600)
    if not is_stale and cached is not None:
        return cached
    stale_data = cached

    if market == "A股":
        # 按代码补一小批（搜索结果用）。全量只加载了几十行，搜 600519 时那张表
        # 只有代码和名称、价格列全是「—」—— 这里把命中的代码补成和表格一模一样的整行。
        if scope == "codes":
            want = [c for c in _codes.split(",") if c][:60]
            if not want:
                return {"items": [], "page": 1, "page_size": 0, "total": 0,
                        "scope": "codes"}
            quote_map = fetch_quote_rows(want)
            items = [v for v in (quote_map or {}).values() if v]
            if items:
                wrapped = {"items": items, "page": 1, "page_size": len(items),
                           "total": len(items), "scope": "codes"}
                cache_set(cache_key, wrapped)
                return wrapped
            return stale_data if stale_data is not None else {
                "items": [], "page": 1, "page_size": 0, "total": 0, "scope": "codes"}

        # 全量：走新浪排行通道。关键点是排序由服务端做 —— 这样「按涨幅排」排的是
        # 全市场 5000+ 只，而不是只排当前页那 50 只。
        if scope == "all":
            if sort in _SINA_SORT:
                sina_sort = _SINA_SORT[sort]
                sina_asc = 1 if order == "asc" else 0
            else:
                sina_sort, sina_asc = _SINA_SORT_DEFAULT
            rank = fetch_sina_rank(board=board, page=page, num=page_size,
                                   sort=sina_sort, asc=sina_asc)
            if rank and rank.get("items"):
                enrich_vol_ratio(rank["items"])     # 量比只有腾讯有，只补当前页
                rank.update({"scope": "all", "sort": sort, "order": order,
                             "board": board, "total": rank.get("total") or 0})
                cache_set(cache_key, rank)
                return rank
            if stale_data is not None:
                return stale_data
            return {"items": [], "page": page, "page_size": page_size, "total": 0,
                    "scope": "all", "sort": sort, "order": order, "board": board,
                    "source": "unavailable"}

        if scope == "emwatch":
            # 东财自选（客户端账号下那份），只取 A 股；港股/美股/期货不属于这个市场页。
            # 不碰本地 watchlist 表，所以先于 get_db 处理（库坏了也照样能看自选）。
            try:
                from core import em_watchlist
                symbols = em_watchlist.a_codes()
            except Exception as e:
                print(f"[quotes A股] emwatch read failed: {e}")
                symbols = []
        else:
            try:
                db = get_db()
                c = db.cursor()
                c.execute("SELECT symbol FROM watchlist WHERE market='A股' AND enabled=1 ORDER BY symbol")
                symbols = [r["symbol"] for r in c.fetchall()]
            except Exception as e:
                print(f"[quotes A股] db read failed: {e}")
                symbols = []
        if not symbols:
            return stale_data if stale_data is not None else []
        total = len(symbols)
        if scope != "watchlist":
            symbols = symbols[(page - 1) * page_size: page * page_size]
        quote_map = fetch_quote_rows(symbols)
        if not quote_map:
            return stale_data if stale_data is not None else []
        wrapped = {"items": list(quote_map.values()), "page": page,
                   "page_size": page_size, "total": total, "scope": scope}
        cache_set(cache_key, wrapped)
        return wrapped

    # 美股走 core/us_market.py（东财 clist 全市场 + 新浪 gb_ 自选 + 库内日K补指标）
    if market == "美股":
        try:
            from core import us_market
            wrapped = us_market.get_quotes(get_db, scope=scope, page=page,
                                           page_size=page_size)
        except Exception as e:
            print(f"[quotes 美股] {e}")
            wrapped = None
        if wrapped and wrapped.get("items"):
            cache_set(cache_key, wrapped)
            return wrapped
        return stale_data if stale_data is not None else []

    # 黄金/石油 使用 Sina 行情接口（东方财富 API 国内部分网络被封）
    SINA_MARKET_SYMBOLS = {
        "黄金": ["hf_GC", "hf_SI"],
        "石油": ["hf_CL", "hf_NG"],
    }
    if market in SINA_MARKET_SYMBOLS:
        symbols = SINA_MARKET_SYMBOLS[market]
        results = _fetch_sina_misc(symbols)
        if results:
            cache_set(cache_key, results)
            return results
        return stale_data if stale_data is not None else []

    # 期货走 core/futures_service.py（新浪 nf_ 连续合约）。
    # 原来这条走东财 clist 的 fs=m:113,m:114,...，但本机到 push2.eastmoney.com 直接
    # TCP 连不上（curl 返回 000）→ 期货 tab 永远是「暂无数据」。和 A 股换新浪排行同理。
    if market == "期货":
        try:
            from core import futures_service
            items = futures_service.get_quotes()
        except Exception as e:
            print(f"[quotes 期货] {e}")
            items = []
        if items:
            cache_set(cache_key, items)
            return items
        return stale_data if stale_data is not None else []

    fs_map = {
        "港股": "m:128+t:3,m:128+t:4,m:128+t:1,m:128+t:2",
        "ETF": "b:MK0021,b:MK0022,b:MK0023,b:MK0024",
        "现货": "m:122",
    }
    fs = fs_map.get(market)
    if not fs:
        return []
    data = fetch_eastmoney(
        "http://push2.eastmoney.com/api/qt/clist/get",
        {"pn": 1, "pz": 5000, "po": 1, "np": 1, "fltt": 2, "invt": 2, "fid": "f12",
         "fs": fs, "fields": "f12,f14,f2,f3,f4,f5,f6,f15,f16,f17,f18"},
    )
    if not data:
        return stale_data if stale_data is not None else []
    raw = data.get("data", {}).get("diff", {})
    item_list = list(raw.values()) if isinstance(raw, dict) else (raw or [])
    results = []
    for item in item_list:
        try:
            price = float(item.get("f2", 0) or 0)
            prev = float(item.get("f18", 0) or 0) or price
        except (ValueError, TypeError):
            continue
        results.append({
            "symbol": item.get("f12", ""), "name": item.get("f14", ""),
            "price": price, "change_pct": float(item.get("f3", 0)),
            "volume": float(item.get("f5", 0)),
            "high": float(item.get("f15", 0)), "low": float(item.get("f16", 0)),
            "open": float(item.get("f17", 0)), "prev_close": prev,
            "rsi14": 50.0, "signal": "hold",
        })
    cache_set(cache_key, results)
    return results


# ── 技术指标 ──────────────────────────────────────────────────────────────────
def calc_rsi(closes, period=14):
    """计算 RSI 相对强弱指数（最新值）。

    Args:
        closes (list[float]): 收盘价序列。
        period (int): 计算周期，默认 14。

    Returns:
        float: RSI 值；数据不足或异常时返回 50。
    """
    try:
        import pandas as pd
        s = pd.Series(closes)
        delta = s.diff()
        gain = delta.clip(lower=0).rolling(period).mean()
        loss = (-delta.clip(upper=0)).rolling(period).mean()
        rs = gain / loss
        return float((100 - (100 / (1 + rs))).iloc[-1])
    except Exception:
        return 50


def calc_macd(closes, fast=12, slow=26, signal=9):
    """计算 MACD，返回最新的 (dif, dea, hist)。

    Args:
        closes (list[float]): 收盘价序列。
        fast (int): 快线周期，默认 12。
        slow (int): 慢线周期，默认 26。
        signal (int): 信号线周期，默认 9。

    Returns:
        tuple[float, float, float]: (dif, dea, hist)；数据不足时返回 (0,0,0)。
    """
    try:
        import pandas as pd
        s = pd.Series(closes)
        if len(s) < slow + signal:
            return 0.0, 0.0, 0.0
        ema_fast = s.ewm(span=fast, adjust=False).mean()
        ema_slow = s.ewm(span=slow, adjust=False).mean()
        dif = ema_fast - ema_slow
        dea = dif.ewm(span=signal, adjust=False).mean()
        hist = (dif - dea) * 2
        return float(dif.iloc[-1]), float(dea.iloc[-1]), float(hist.iloc[-1])
    except Exception:
        return 0.0, 0.0, 0.0


def calc_ma_cross(closes, short=5, long=20):
    """MA 金叉/死叉信号。

    Args:
        closes (list[float]): 收盘价序列。
        short (int): 短周期，默认 5。
        long (int): 长周期，默认 20。

    Returns:
        int: +1（金叉/多头）/ -1（死叉/空头）/ 0（不足数据）。
    """
    try:
        import pandas as pd
        s = pd.Series(closes)
        if len(s) < long + 1:
            return 0
        ms = s.rolling(short).mean()
        ml = s.rolling(long).mean()
        if pd.isna(ms.iloc[-2]) or pd.isna(ml.iloc[-2]):
            return 0
        prev_above = ms.iloc[-2] > ml.iloc[-2]
        curr_above = ms.iloc[-1] > ml.iloc[-1]
        if curr_above and not prev_above:
            return 1
        if not curr_above and prev_above:
            return -1
        return 1 if curr_above else -1
    except Exception:
        return 0


def calc_composite_signal(closes, mf_ratio=None):
    """多因子复合打分。

    Args:
        closes (list[float]): 收盘价序列（建议 ≥ 60 日）。
        mf_ratio (float | None): 主力资金净占比 (%)，可选。

    Returns:
        tuple[str, float, dict]: (label, score, breakdown)。
            label 取值：strong_buy / buy / hold / sell / strong_sell。
    """
    rsi = calc_rsi(closes)
    dif, dea, hist = calc_macd(closes)
    ma_cross = calc_ma_cross(closes)
    rsi_sig = 1 if rsi < 30 else (-1 if rsi > 70 else 0)
    macd_sig = 1 if hist > 0 else (-1 if hist < 0 else 0)
    mf_sig = 0 if mf_ratio is None else (1 if mf_ratio > 5 else (-1 if mf_ratio < -5 else 0))
    score = 0.8 * rsi_sig + 1.2 * macd_sig + 1.0 * ma_cross + 1.5 * mf_sig
    if score >= 2.0:
        label = "strong_buy"
    elif score >= 1.0:
        label = "buy"
    elif score <= -2.0:
        label = "strong_sell"
    elif score <= -1.0:
        label = "sell"
    else:
        label = "hold"
    breakdown = {
        "rsi": {"value": round(rsi, 1), "signal": rsi_sig},
        "macd": {"dif": round(dif, 4), "dea": round(dea, 4), "hist": round(hist, 4), "signal": macd_sig},
        "ma": {"signal": ma_cross},
        "moneyflow": {"r0x_ratio": (round(mf_ratio, 2) if mf_ratio is not None else None), "signal": mf_sig},
    }
    return label, round(score, 2), breakdown
