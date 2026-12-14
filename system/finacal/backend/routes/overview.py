"""概览页聚合接口。

一次请求把「A股 / 港股 / 美股」的最新情况打包返回，避免前端并发打十几个请求。

数据来源：
- 指数行情 + 成交额：腾讯 qt.gtimg.cn（一次请求返回 9 个指数的名称/现价/涨跌额/涨跌幅）。
  东财 push2（ulist.np）在本机网络被直接断连（push2delay / 82.push2 / push2his 镜像同样不通），
  因此指数行情走腾讯。
- 市场宽度（涨跌家数）：新浪 Market_Center 全市场列表（一次拉全部 A 股，自行统计涨/平/跌）。
- 涨跌停家数：涨停取东财 push2ex 涨停池（data.tc，精确）；东财跌停池当前返回 rc=206，
  跌停只能用同一份新浪全市场列表按各板涨跌停幅度估算。
- 板块领涨领跌：新浪板块行情（industry / concept）。
- 两融余额：东财 datacenter-web RPTA_RZRQ_LSHJ。
- 迷你走势线：腾讯日 K（近 20 个交易日收盘价，CN/HK 走 fqkline，美股走 usfqkline）。

单块失败只让该块为 null，不影响其余区块。
"""

import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from flask import Blueprint, jsonify, request


# 概览固定追踪的指数：key -> 分组名 + [(腾讯代码, 展示名)]
MARKET_GROUPS = [
    ("cn", "A股", [
        ("sh000001", "上证指数"),
        ("sz399001", "深证成指"),
        ("sz399006", "创业板指"),
        ("sh000688", "科创50"),
    ]),
    ("hk", "港股", [
        ("hkHSI", "恒生指数"),
        ("hkHSTECH", "恒生科技"),
        ("hkHSCEI", "国企指数"),
        ("hkHSCCI", "红筹指数"),
    ]),
    ("us", "美股", [
        ("usDJI", "道琼斯"),
        ("usIXIC", "纳斯达克"),
        ("usINX", "标普500"),
        ("usHXC", "中概金龙"),
    ]),
]

TX_QUOTE = "https://qt.gtimg.cn/q="
# web.ifzq.gtimg.cn 现在会回一段 JS 反爬挑战页（港股 K 线直接空），proxy.finance 同源接口正常
TX_KLINE = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get"
TX_US_KLINE = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/usfqkline/get"

EM_ZT_POOL = "https://push2ex.eastmoney.com/getTopicZTPool"
EM_DATACENTER = "https://datacenter-web.eastmoney.com/api/data/v1/get"

SINA_INDUSTRY = "https://money.finance.sina.com.cn/q/view/newSinaHy.php"
SINA_CONCEPT = "https://money.finance.sina.com.cn/q/view/newFLJK.php?param=class"
SINA_ALL_STOCKS = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                   "Market_Center.getHQNodeDataSimple")
SINA_HK_LIST = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                "Market_Center.getHKStockData")

# 美股板块温度计：11 个 SPDR 行业 ETF（一次腾讯请求）
US_SECTORS = [
    ("usXLK", "科技"), ("usXLF", "金融"), ("usXLE", "能源"), ("usXLV", "医疗"),
    ("usXLI", "工业"), ("usXLY", "可选消费"), ("usXLP", "必需消费"), ("usXLU", "公用事业"),
    ("usXLB", "材料"), ("usXLRE", "房地产"), ("usXLC", "通讯"),
]

SPARK_POINTS = 40

# 迷你走势线缓存：{"ts": 抓取时刻, "data": {code: [closes]}}
_SPARK_CACHE = {"ts": 0.0, "data": None}
# 港股全市场红绿（47 页翻页，2s）+ 美股广度样本，都别每次刷新重拉
_HK_BREADTH_CACHE = {"ts": 0.0, "data": None}
_US_BREADTH_CACHE = {"ts": 0.0, "data": None}
# 美股广度样本池：tools/gen_us_breadth_pool.py 生成（新浪按市值排序的 symbol）
_US_POOL_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data", "us_breadth_pool.json")


def _to_float(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _market_status(key, now):
    """按北京时间粗略判断各市场状态（节假日不单独判断）。"""
    hm = now.hour * 60 + now.minute
    weekday = now.weekday() < 5
    if key == "cn":
        if not weekday:
            return "休市"
        if 570 <= hm < 690 or 780 <= hm < 900:
            return "交易中"
        return "未开盘" if hm < 570 else "已收盘"
    if key == "hk":
        if not weekday:
            return "休市"
        if 570 <= hm < 720 or 780 <= hm < 970:
            return "交易中"
        return "未开盘" if hm < 570 else "已收盘"
    # 美股：夏令时 21:30-04:00，冬令时 22:30-05:00，取保守区间
    if hm >= 1290 or hm < 240:
        return "交易中"
    return "已收盘"


def _parse_sina_sector(text):
    """解析新浪板块文本：new_xxx,板块名,家数,均价,涨跌额,涨跌幅,...,领涨股名。"""
    rows = []
    for block in re.findall(r'"[^"]+":"(.*?)"', text):
        parts = block.split(",")
        if len(parts) < 13:
            continue
        rows.append({
            "name": parts[1],
            "change_pct": _to_float(parts[5]),
            "leader": parts[12],
            "leader_pct": _to_float(parts[9]),
        })
    return rows


def _index_rows(group_key, quotes, sparks):
    """把一个市场的指数拼成「现价 / 涨跌幅 / 当日振幅 / 近 20 日」四件套。

    港股、美股共用：这两个市场拿不到全市场涨跌家数，靠指数的振幅和 20 日斜率
    表达「今天晃不晃、这段时间往哪走」。
    """
    rows = []
    try:
        items = next(g for k, _, g in MARKET_GROUPS if k == group_key)
    except StopIteration:
        return rows
    for code, display in items:
        q = quotes.get(code) or {}
        pts = sparks.get(code) or []
        high, low = q.get("high"), q.get("low")
        amplitude = ((high - low) / low * 100) if high and low else None
        chg20 = ((pts[-1] - pts[0]) / pts[0] * 100) if len(pts) >= 2 and pts[0] else None
        rows.append({
            "code": code,
            "name": display or q.get("name"),
            "price": q.get("price"),
            "change_pct": q.get("change_pct"),
            "high": high,
            "low": low,
            "amplitude": amplitude,
            "chg20": chg20,
            "spark": pts,
        })
    return rows


def create_overview_blueprint(deps):
    """创建概览页 Blueprint。

    依赖：
        fetch_eastmoney: 通用东财 API 请求函数 (url, params, timeout) -> dict
        cache_get / cache_set: 缓存读写
        session_factory: 可选，返回带 headers 的 requests Session（腾讯/新浪/数据中心用）
    """
    overview_bp = Blueprint('overview', __name__)

    fetch_eastmoney = deps['fetch_eastmoney']
    cache_get = deps['cache_get']
    cache_set = deps['cache_set']
    session_factory = deps.get('session_factory')

    def _get(url, params=None, encoding='gbk', referer=None):
        if not session_factory:
            return ''
        try:
            s = session_factory()
            # Referer 逐请求传，别改 session.headers——session 是线程内复用的，
            # 改 header 会污染同线程后续请求（港股翻 47 页时尤其明显）。
            hdrs = {'Referer': referer} if referer else None
            r = s.get(url, params=params, headers=hdrs, timeout=6, verify=False)
            r.encoding = encoding
            return r.text or ''
        except Exception:
            return ''

    def _fetch_quotes():
        """腾讯一次请求取回 9 个指数行情，并顺带汇总沪深两市成交额（元→亿元）。"""
        codes = [c for _, _, items in MARKET_GROUPS for c, _ in items]
        text = _get(TX_QUOTE + ",".join(codes), referer='https://gu.qq.com/')
        quotes, amount = {}, 0.0
        for line in (text or "").splitlines():
            line = line.strip()
            if not line.startswith("v_"):
                continue
            head, _, payload = line.partition("=")
            code = head[2:]
            payload = payload.strip().strip('";')
            parts = payload.split("~")
            if len(parts) < 33:
                continue
            high = _to_float(parts[33]) if len(parts) > 33 else 0.0
            low = _to_float(parts[34]) if len(parts) > 34 else 0.0

            quotes[code] = {
                "name": parts[1],
                "price": _to_float(parts[3]),
                "change": _to_float(parts[31]),
                "change_pct": _to_float(parts[32]),
                "high": high if high > 0 else None,
                "low": low if low > 0 and (high <= 0 or low <= high) else None,
                # 7 号位：A股=成交量(手)、港股=成交额(万港元)、美股=成交量(股)
                "raw6": _to_float(parts[6]) if len(parts) > 6 else 0.0,
            }
            # 34 号位是「现价/成交量/成交额」，只有 A 股是这个格式
            tail = parts[35].split("/") if len(parts) > 35 else []
            if code in ("sh000001", "sz399001") and len(tail) > 2:
                amount += _to_float(tail[2]) / 1e8
        return quotes, round(amount, 1)

    def _fetch_breadth():
        """新浪全市场列表统计涨/平/跌家数，并按涨跌停幅度估算涨停/跌停家数。

        涨停家数随后会被东财涨停池的精确值覆盖（东财跌停池接口当前返回 rc=206，
        所以跌停只能用这份全市场列表据涨跌停幅度判断：主板 ±10%、创业板/科创 ±20%、
        ST ±5%）。
        """
        text = _get(SINA_ALL_STOCKS, {
            "page": 1, "num": 6000, "sort": "changepercent", "asc": 0,
            "node": "hs_a", "_s_r_a": "page",
        }, encoding='utf-8', referer='https://finance.sina.com.cn/')
        if not text:
            return None
        try:
            rows = json.loads(text)
        except Exception:
            return None
        up = flat = down = limit_up = limit_down = 0
        for row in rows or []:
            row = row or {}
            pct = _to_float(row.get("changepercent"))
            if pct > 0:
                up += 1
            elif pct < 0:
                down += 1
            else:
                flat += 1
            code = str(row.get("code") or "")
            name = str(row.get("name") or "")
            if code.startswith(("30", "688")):
                limit = 20
            elif "ST" in name.upper():
                limit = 5
            else:
                limit = 10
            if pct >= limit - 0.4:
                limit_up += 1
            elif pct <= -(limit - 0.4):
                limit_down += 1
        # 全市场 5000+ 只：样本太小说明新浪只回了默认一页（10 条）或被限流，
        # 当成失败返回 None，让前端显示「暂无」，而不是拿 10 只冒充全市场红绿
        if not (up or down) or (up + flat + down) < 1000:
            return None
        return {
            "up": up, "flat": flat, "down": down,
            "sample": up + flat + down, "scope": "全市场",
            "limit_up": limit_up, "limit_down": limit_down,
        }

    def _fetch_limit_up():
        """涨停家数（东财涨停池 data.tc，精确值；取不到时用新浪估算值兜底）。"""
        today = time.strftime("%Y%m%d")
        try:
            data = fetch_eastmoney(EM_ZT_POOL, {
                "ut": "7eea3edcaed734bea9cbfc24409ed989",
                "dpt": "wz.ztzt",
                "Pageindex": 0,
                "pagesize": 1,
                "sort": "fbt:asc",
                "date": today,
                "_": int(time.time() * 1000),
            }, timeout=6)
            tc = ((data or {}).get("data") or {}).get("tc")
            return int(tc) if tc is not None else None
        except Exception:
            return None

    def _fetch_hk_breadth():
        """港股红绿对比：**全市场** 2800+ 只（新浪港股列表翻页，每页硬上限 60 条）。

        新浪这个接口单页最多 60 条，全市场要翻 47 页。并发 10 路约 2s，结果缓存 180s，
        免得每次刷新页面都打 47 个请求。翻页成功率过低时退回缓存/前 60 只并标 partial。
        """
        cached = _HK_BREADTH_CACHE
        if cached["data"] and time.time() - cached["ts"] < 180:
            return cached["data"]

        def one(page):
            text = _get(SINA_HK_LIST, {
                "page": page, "num": 60, "sort": "amount", "asc": 0,
                "node": "qbgg_hk", "_s_r_a": "page",
            }, encoding='utf-8', referer='https://finance.sina.com.cn/')
            try:
                return json.loads(text) if text else []
            except Exception:
                return []

        pages = list(range(1, 48))
        rows, ok = [], 0
        # 16 路并发：实测 47 页 6.6s(10 路新建连接) → 3.3s(16 路复用连接)
        with ThreadPoolExecutor(max_workers=16) as pool:
            for data in pool.map(one, pages):
                if data:
                    ok += 1
                rows.extend(data or [])
        if ok < len(pages) * 0.6:      # 大面积失败说明被限流，别拿残缺样本冒充全市场
            return cached["data"]
        up = flat = down = 0
        amt = 0.0
        n = 0
        for r in rows:
            if _to_float(r.get("lasttrade")) <= 0:
                continue
            n += 1
            pct = _to_float(r.get("changepercent"))
            if pct > 0:
                up += 1
            elif pct < 0:
                down += 1
            else:
                flat += 1
            amt += _to_float(r.get("amount"))
        if n < 1000:
            return cached["data"]
        out = {"up": up, "flat": flat, "down": down, "sample": n,
               "amount": round(amt / 1e8, 1), "scope": "全市场"}
        _HK_BREADTH_CACHE["ts"] = time.time()
        _HK_BREADTH_CACHE["data"] = out
        return out

    def _fetch_us_breadth():
        """美股红绿对比：市值前 N 只（池子来自 tools/gen_us_breadth_pool.py）。

        美股全市场在新浪要翻 900+ 页、东财 push2 在本机不通，所以用「市值前 562 只」
        当广度样本（覆盖绝大部分市值），运行时用腾讯批量报价 60 只/请求，1s 内拿全。
        """
        cached = _US_BREADTH_CACHE
        if cached["data"] and time.time() - cached["ts"] < 120:
            return cached["data"]
        try:
            with open(_US_POOL_PATH, encoding='utf-8') as f:
                pool = json.load(f).get("items") or []
        except Exception:
            pool = []
        syms = [r.get("symbol") for r in pool if r.get("symbol")]
        if not syms:
            return None

        def batch(chunk):
            codes = ",".join("us" + s for s in chunk)
            text = _get(TX_QUOTE + codes, referer='https://gu.qq.com/')
            out = []
            for line in (text or "").splitlines():
                line = line.strip()
                if not line.startswith("v_"):
                    continue
                parts = line.partition("=")[2].strip().strip('";').split("~")
                if len(parts) < 33:
                    continue
                out.append((_to_float(parts[3]), _to_float(parts[32])))
            return out

        groups = [syms[i:i + 60] for i in range(0, len(syms), 60)]
        rows = []
        with ThreadPoolExecutor(max_workers=8) as pool_exec:
            for part in pool_exec.map(batch, groups):
                rows.extend(part)
        up = flat = down = 0
        for price, pct in rows:
            if price <= 0:
                continue
            if pct > 0:
                up += 1
            elif pct < 0:
                down += 1
            else:
                flat += 1
        n = up + flat + down
        if n < 100:
            return cached["data"]
        out = {"up": up, "flat": flat, "down": down, "sample": n,
               "scope": "市值前 %d 只" % n}
        _US_BREADTH_CACHE["ts"] = time.time()
        _US_BREADTH_CACHE["data"] = out
        return out

    def _fetch_us_sectors():
        """美股板块温度：11 个 SPDR 行业 ETF，一次请求拿全（美股没有全市场涨跌家数）。"""
        codes = ",".join(c for c, _ in US_SECTORS)
        label = dict(US_SECTORS)
        text = _get(TX_QUOTE + codes, referer='https://gu.qq.com/')
        rows = []
        for line in (text or "").splitlines():
            line = line.strip()
            if not line.startswith("v_"):
                continue
            head, _, payload = line.partition("=")
            code = head[2:]
            parts = payload.strip().strip('";').split("~")
            if len(parts) < 33:
                continue
            rows.append({
                "code": code,
                "name": label.get(code) or parts[1],
                "etf": parts[1],
                "price": _to_float(parts[3]),
                "change_pct": _to_float(parts[32]),
            })
        if not rows:
            return None
        rows.sort(key=lambda x: x["change_pct"], reverse=True)
        return rows

    def _fetch_margin():
        """两融余额（沪深北合计）与较上一交易日的增减。"""
        if not session_factory:
            return None
        try:
            s = session_factory()
            r = s.get(EM_DATACENTER, params={
                "reportName": "RPTA_RZRQ_LSHJ",
                "columns": "ALL",
                "pageNumber": 1,
                "pageSize": 2,
                "sortColumns": "DIM_DATE",
                "sortTypes": -1,
                "source": "WEB",
                "client": "WEB",
            }, timeout=8, verify=False)
            rows = ((r.json() or {}).get("result") or {}).get("data") or []
            if not rows:
                return None
            cur = rows[0]
            prev = rows[1] if len(rows) > 1 else {}
            total = cur.get("RZRQYE")
            prev_total = prev.get("RZRQYE")
            return {
                "date": (cur.get("DIM_DATE") or "")[:10],
                "balance": round(_to_float(total) / 1e8, 1) if total else None,
                "delta": round((_to_float(total) - _to_float(prev_total)) / 1e8, 1)
                if total and prev_total else None,
            }
        except Exception:
            return None

    def _fetch_sectors():
        """行业/概念板块领涨领跌（新浪，各一次请求）。"""
        industry = _parse_sina_sector(_get(SINA_INDUSTRY, referer='https://finance.sina.com.cn/'))
        concept = _parse_sina_sector(_get(SINA_CONCEPT, referer='https://finance.sina.com.cn/'))
        if not industry and not concept:
            return None
        industry.sort(key=lambda x: x["change_pct"], reverse=True)
        concept.sort(key=lambda x: x["change_pct"], reverse=True)
        return {
            "industry_up": industry[:3],
            "industry_down": industry[-3:] if industry else [],
            "concept_up": concept[:3],
        }

    def _fetch_sparks():
        """12 条指数近 20 个交易日收盘价，用于卡片里的迷你走势线。

        结果缓存 90s：概览一次 + 三个市场深度各一次都要它，12 条 K 线并发打腾讯
        很容易被限流（一旦被限流，港股的「20 日」列就全是 —）。
        """
        now_ts = time.time()
        if _SPARK_CACHE["data"] and now_ts - _SPARK_CACHE["ts"] < 90:
            return _SPARK_CACHE["data"]
        codes = [c for _, _, items in MARKET_GROUPS for c, _ in items]

        def one(code):
            url = TX_US_KLINE if code.startswith("us") else TX_KLINE
            text = _get(url, {"param": code + ",day,,,20,qfq"}, encoding='utf-8',
                       referer='https://gu.qq.com/')
            if not text:
                return code, []
            try:
                room = ((json.loads(text).get("data") or {}).get(code) or {})
            except Exception:
                return code, []
            rows = room.get("day") or room.get("qfqday") or []
            closes = []
            for row in rows:
                if isinstance(row, (list, tuple)) and len(row) > 2:
                    val = _to_float(row[2])
                    if val > 0:
                        closes.append(val)
            return code, closes[-SPARK_POINTS:]

        result = {code: [] for code in codes}
        with ThreadPoolExecutor(max_workers=12) as pool:
            futures = [pool.submit(one, code) for code in codes]
            for fut in futures:
                try:
                    code, pts = fut.result(timeout=12)
                    result[code] = pts
                except Exception:
                    continue
        if any(result.values()):        # 全空说明整轮被限流，别写进缓存
            _SPARK_CACHE["ts"] = now_ts
            _SPARK_CACHE["data"] = result
        return result

    # ────────────────────────────────────────────────────────────
    # 港股 / 美股榜单（新浪列表接口，每页硬上限 60 / 20 条）
    # ────────────────────────────────────────────────────────────

    def _hk_rank(asc):
        """新浪港股列表按涨跌幅排序取一页（asc=0 涨幅榜 / 1 跌幅榜）。"""
        text = _get(SINA_HK_LIST, {
            "page": 1, "num": 60, "sort": "changepercent", "asc": asc,
            "node": "qbgg_hk", "_s_r_a": "page",
        }, encoding='utf-8', referer='https://finance.sina.com.cn/')
        try:
            rows = json.loads(text) if text else []
        except Exception:
            return []
        out = []
        for r in rows or []:
            price = _to_float(r.get("lasttrade"))
            if price <= 0:
                continue
            chg = _to_float(r.get("changepercent"))
            if abs(chg) < 0.01:            # 停牌/无成交，进榜也是噪音
                continue
            out.append({
                "code": str(r.get("symbol") or ""),
                "name": str(r.get("name") or ""),
                "price": price,
                "change_pct": chg,
                "amount": _to_float(r.get("amount")) / 1e8,   # 单位：亿
            })
        return out

    # ────────────────────────────────────────────────────────────
    # 主接口：三张市场卡片 + 迷你走势线（只做这两件事，尽量快）
    # ────────────────────────────────────────────────────────────

    def _build_cards():
        started = time.time()
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_quotes = pool.submit(_fetch_quotes)
            f_sparks = pool.submit(_fetch_sparks)
            try:
                quotes, _amount = f_quotes.result(timeout=20)
            except Exception:
                quotes, _amount = {}, 0.0
            try:
                sparks = f_sparks.result(timeout=20) or {}
            except Exception:
                sparks = {}

        now = datetime.now()
        markets = []
        for key, group_name, items in MARKET_GROUPS:
            rows = []
            for code, display in items:
                q = quotes.get(code) or {}
                rows.append({
                    "code": code,
                    "name": display or q.get("name"),
                    "price": q.get("price"),
                    "change": q.get("change"),
                    "change_pct": q.get("change_pct"),
                    "high": q.get("high"),
                    "low": q.get("low"),
                    "spark": sparks.get(code) or [],
                })
            markets.append({
                "key": key,
                "name": group_name,
                "status": _market_status(key, now),
                "items": rows,
            })

        return {
            "markets": markets,
            "updated": now.strftime("%H:%M:%S"),
            "elapsed": round(time.time() - started, 2),
        }

    # ────────────────────────────────────────────────────────────
    # 深度接口：点哪张卡片，下面就展示哪个市场的数据
    #   cn → 市场宽度 + 两融 + 板块领涨领跌
    #   hk → 涨幅榜 / 跌幅榜（过滤低成交额）
    #   us → 三大指数摘要 + 涨跌幅榜 Top3（免费接口没有全市场宽度）
    # ────────────────────────────────────────────────────────────

    def _build_depth_cn():
        started = time.time()
        with ThreadPoolExecutor(max_workers=6) as pool:
            f_quotes = pool.submit(_fetch_quotes)
            f_sparks = pool.submit(_fetch_sparks)
            f_breadth = pool.submit(_fetch_breadth)
            f_limit = pool.submit(_fetch_limit_up)
            f_margin = pool.submit(_fetch_margin)
            f_sectors = pool.submit(_fetch_sectors)
            futures = [f_quotes, f_sparks, f_breadth, f_limit, f_margin, f_sectors]
            results = []
            for fut in futures:
                try:
                    results.append(fut.result(timeout=20))
                except Exception:
                    results.append(None)
        quotes, amount = results[0] or ({}, 0)
        sparks = results[1] or {}
        breadth, limit_up, margin, sectors = results[2:]

        if breadth:
            breadth["amount"] = amount
            if limit_up is not None:
                breadth["limit_up"] = limit_up
        sectors = sectors or {}
        return {
            "market": "cn",
            "kind": "breadth",
            "indexes": _index_rows("cn", quotes, sparks),
            "breadth": breadth,
            "margin": margin,
            "sectors": {
                "industry_up": sectors.get("industry_up") or [],
                "industry_down": sectors.get("industry_down") or [],
                "concept_up": sectors.get("concept_up") or [],
            },
            "note": "沪深两市 · 不含北交所 · 涨跌家数来自新浪全市场列表",
            "updated": datetime.now().strftime("%H:%M:%S"),
            "elapsed": round(time.time() - started, 2),
        }

    def _build_depth_hk():
        started = time.time()
        # 指数（振幅/20 日）+ 涨跌榜 + 红绿对比 并发拉取
        with ThreadPoolExecutor(max_workers=5) as pool:
            f_quotes = pool.submit(_fetch_quotes)
            f_sparks = pool.submit(_fetch_sparks)
            f_up = pool.submit(_hk_rank, 0)
            f_down = pool.submit(_hk_rank, 1)
            f_breadth = pool.submit(_fetch_hk_breadth)
            futures = [f_quotes, f_sparks, f_up, f_down, f_breadth]
            results = []
            for fut in futures:
                try:
                    results.append(fut.result(timeout=20))
                except Exception:
                    results.append(None)
        quotes = (results[0] or ({}, 0))[0]
        sparks = results[1] or {}
        # 开盘初期涨幅榜首屏全是暴涨小票，门槛给 0.1 亿会把榜单滤空 → 降到 0.02 亿
        up = [r for r in (results[2] or []) if (r.get("amount") or 0) >= 0.02][:5]
        down = [r for r in (results[3] or []) if (r.get("amount") or 0) >= 0.02][:5]
        breadth = results[4]
        # 恒指 7 号位是「成交额（万港元）」→ 亿港元
        turnover = round((quotes.get("hkHSI") or {}).get("raw6", 0) / 1e4, 1) or None
        return {
            "market": "hk",
            "kind": "rank",
            "indexes": _index_rows("hk", quotes, sparks),
            "breadth": breadth,
            "turnover": turnover,
            "up": up,
            "down": down,
            "note": "港股红绿为全市场（新浪港股列表翻页统计）；成交额为港股大市成交",
            "updated": datetime.now().strftime("%H:%M:%S"),
            "elapsed": round(time.time() - started, 2),
        }

    def _build_depth_us():
        started = time.time()
        with ThreadPoolExecutor(max_workers=4) as pool:
            f_quotes = pool.submit(_fetch_quotes)
            f_sparks = pool.submit(_fetch_sparks)
            f_sectors = pool.submit(_fetch_us_sectors)
            f_breadth = pool.submit(_fetch_us_breadth)
            futures = [f_quotes, f_sparks, f_sectors, f_breadth]
            results = []
            for fut in futures:
                try:
                    results.append(fut.result(timeout=20))
                except Exception:
                    results.append(None)
        quotes = (results[0] or ({}, 0))[0]
        sparks = results[1] or {}
        sectors = results[2] or []
        breadth = results[3]
        if not breadth and sectors:      # 池子拿不到时退回行业 ETF 口径
            breadth = {
                "up": len([s for s in sectors if s["change_pct"] > 0]),
                "flat": len([s for s in sectors if s["change_pct"] == 0]),
                "down": len([s for s in sectors if s["change_pct"] < 0]),
                "sample": len(sectors),
                "scope": "%d 个行业 ETF" % len(sectors),
            }
        return {
            "market": "us",
            "kind": "summary",
            "indexes": _index_rows("us", quotes, sparks),
            "breadth": breadth,
            "sectors": sectors,
            "up": sectors[:3],
            "down": sectors[-3:][::-1],
            "note": "红绿对比为市值前 %s 只个股（美股无免费全市场涨跌家数）；板块用 11 个 SPDR 行业 ETF"
                    % ((breadth or {}).get("sample") or "—"),
            "updated": datetime.now().strftime("%H:%M:%S"),
            "elapsed": round(time.time() - started, 2),
        }

    DEPTH_BUILDERS = {
        "cn": _build_depth_cn,
        "hk": _build_depth_hk,
        "us": _build_depth_us,
    }

    # ── stale-while-revalidate ──────────────────────────────────
    # 深度接口一次要拉 5000 只 A 股 / 港股 47 页 / 美股 562 只，2~3 秒。
    # 缓存一过期就同步重建 → 用户每次刷新都得等。改成：旧数据立刻返回，
    # 后台线程去重建，下次进来就是新的（前端另有 localStorage 快照兜首屏）。
    _refreshing = set()
    _refresh_lock = threading.Lock()

    def _bg_refresh(key, builder):
        with _refresh_lock:
            if key in _refreshing:
                return
            _refreshing.add(key)

        def run():
            try:
                cache_set(key, builder())
            except Exception:
                pass
            finally:
                with _refresh_lock:
                    _refreshing.discard(key)

        threading.Thread(target=run, daemon=True).start()

    def _swr(key, ttl, stale_ttl, builder):
        cached, is_stale = cache_get(key, ttl=ttl, stale_ttl=stale_ttl)
        if cached is not None:
            if is_stale:
                _bg_refresh(key, builder)
            return cached
        data = builder()
        cache_set(key, data)
        return data

    def _ttl(trading_sec, idle_sec):
        """交易时段用短 TTL；全天休市时数据基本不动，TTL 放长省重算。"""
        now = datetime.now()
        if any(_market_status(k, now) == "交易中" for k in ("cn", "hk", "us")):
            return trading_sec
        return idle_sec

    @overview_bp.route('/api/overview')
    def api_overview():
        """概览页主数据（三张市场卡片 + 走势线）。SWR：过期也先返回旧数据。"""
        cache_key = 'overview_v2'
        try:
            data = _swr(cache_key, _ttl(45, 300), 3600, _build_cards)
        except Exception as e:
            cached, _ = cache_get(cache_key, ttl=0, stale_ttl=3600)
            if cached is not None:
                return jsonify({"code": 0, "msg": "stale", "data": cached, "ts": int(time.time())})
            return jsonify({"code": 1, "msg": str(e), "data": None}), 500
        return jsonify({"code": 0, "msg": "ok", "data": data, "ts": int(time.time())})

    @overview_bp.route('/api/overview/depth')
    def api_overview_depth():
        """市场深度数据：?market=cn|hk|us。SWR：先给旧数据，后台刷新。"""
        market = (request.args.get('market') or 'cn').lower()
        if market not in DEPTH_BUILDERS:
            market = 'cn'
        cache_key = 'overview_depth_' + market
        builder = DEPTH_BUILDERS[market]
        try:
            data = _swr(cache_key, _ttl(45, 300), 3600, builder)
        except Exception as e:
            cached, _ = cache_get(cache_key, ttl=0, stale_ttl=3600)
            if cached is not None:
                return jsonify({"code": 0, "msg": "stale", "data": cached, "ts": int(time.time())})
            return jsonify({"code": 1, "msg": str(e), "data": None}), 500
        return jsonify({"code": 0, "msg": "ok", "data": data, "ts": int(time.time())})

    # ── 启动预热 ────────────────────────────────────────────────
    # 深度数据冷启动要 3~9 秒（港股翻 47 页最慢），缓存是进程内存，重启就空。
    # 后台线程先在缓存里烘焙一遍，用户点进概览页时就是热的。
    # 纯加速手段：任何异常一律吞掉，不影响服务启动。
    def _warm_start():
        time.sleep(5)                       # 等 Flask 把端口和日志准备好
        for key, builder in (
            [('overview_v2', _build_cards)]
            + [('overview_depth_' + k, b) for k, b in DEPTH_BUILDERS.items()]
        ):
            try:
                if cache_get(key, ttl=0, stale_ttl=None)[0] is None:
                    cache_set(key, builder())
            except Exception:
                pass

    if not os.environ.get('FINACAL_NO_WARM'):
        try:
            threading.Thread(target=_warm_start, daemon=True, name='ov-warm').start()
        except Exception:
            pass

    return overview_bp
