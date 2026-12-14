"""市场与行情相关路由。

本模块只承载 Flask 路由层，实际行情获取、K 线读取、缓存和数据库连接仍由
app.py 注入。这样可以先拆薄路由，保持原有 URL、返回结构和业务函数不变，
降低从单体 app.py 迁移到 Blueprint 的风险。
"""

import time

from flask import Blueprint, jsonify, request, send_from_directory


def create_market_blueprint(deps):
    """创建市场行情 Blueprint。

    deps 是从 app.py 传入的依赖字典，用于避免 routes 模块反向 import app.py
    造成循环依赖。后续服务层抽离完成后，可以逐步替换为 services/repositories。
    """
    market_bp = Blueprint('market', __name__)

    # 依赖注入：保持路由层轻量，只负责解析请求和组织响应。
    get_stock_quotes = deps['get_stock_quotes']
    get_kline = deps['get_kline']
    get_db = deps['get_db']
    fetch_zzshare_a_stocks = deps['fetch_zzshare_a_stocks']
    fetch_eastmoney = deps['fetch_eastmoney']
    fetch_sina_quotes = deps['fetch_sina_quotes']
    cache_get = deps['cache_get']
    cache_set = deps['cache_set']

    def _fallback_range_change(codes, days):
        """deps 没注入 fetch_range_change 时直接走 core（老调用方不用改）。"""
        from core.data_service import fetch_range_change
        return fetch_range_change(codes, days)

    def _fallback_bars_batch(codes, days):
        from core.data_service import fetch_bars_batch
        return fetch_bars_batch(codes, days)

    def _fallback_sectors(codes):
        from core.data_service import fetch_stock_sectors
        return fetch_stock_sectors(codes)

    @market_bp.route('/api/quotes/sectors')
    def api_quotes_sectors():
        """批量取行业 / 地域板块（东财 f100 / f102）。

        表格「行业」列用它；「板块」列在自选链路缺值时也拿它兜底。
        一次最多 200 个代码，服务端按 50 个一批、缓存一周。
        """
        raw = request.args.get('codes') or ''
        codes = [c.strip() for c in raw.split(',') if c.strip()][:200]
        if not codes:
            return jsonify({"code": 1, "msg": "codes required", "data": {}}), 400
        fn = deps.get('fetch_stock_sectors') or _fallback_sectors
        data = fn(codes)
        return jsonify({"code": 0, "msg": "ok", "data": data or {}, "ts": int(time.time())})

    @market_bp.route('/api/kline/bars')
    def api_kline_bars():
        """批量日线（卡片小 K 图）：一次请求喂一整屏卡片。

        逐只打 /api/kline 会变成每屏 30~50 次上游请求，滚两屏就把上游打限流了。
        """
        raw = request.args.get('codes') or ''
        codes = [c.strip() for c in raw.split(',') if c.strip()][:60]
        if not codes:
            return jsonify({"code": 1, "msg": "codes required", "data": {}}), 400
        try:
            days = int(request.args.get('days', 30))
        except (TypeError, ValueError):
            days = 30
        days = min(max(2, days), 60)
        fn = deps.get('fetch_bars_batch') or _fallback_bars_batch
        data = fn(codes, days)
        return jsonify({"code": 0, "msg": "ok", "data": data or {},
                        "days": days, "ts": int(time.time())})

    @market_bp.route('/')
    def index():
        """返回首页，由 Flask 直接托管静态入口文件。"""
        return send_from_directory('.', 'index.html')

    @market_bp.route('/api/quotes')
    def api_quotes():
        """获取市场行情。

        A 股支持 scope/page/page_size/sort/order/board：scope=all 时走新浪排行通道，
        sort 交给服务端排 —— 这样「按涨幅排序」排的是全市场，而不是当前页。
        """ 
        market = request.args.get('market', 'A股')
        scope = request.args.get('scope', 'watchlist')
        page = request.args.get('page', 1)
        page_size = request.args.get('page_size', 100)
        sort = request.args.get('sort', '')
        order = request.args.get('order', 'desc')
        board = request.args.get('board', 'all')
        # scope=codes 时按这批代码取整行（搜索结果补行情用），不参与分页
        codes = request.args.get('codes', '')
        data = get_stock_quotes(market, scope=scope, page=page, page_size=page_size,
                                sort=sort, order=order, board=board, codes=codes)
        return jsonify({"code": 0, "msg": "ok", "data": data, "ts": int(time.time())})

    @market_bp.route('/api/quotes/range')
    def api_quotes_range():
        """近 N 个交易日涨幅（默认 7，前复权）。

        前端传「当前页可见的代码」（50 只左右），服务端 16 路并发拉日 K + 当日缓存。
        全市场 5000+ 只算不起，所以这条接口只按代码列表算，不做全量。
        """
        raw = request.args.get('codes') or ''
        codes = [c.strip() for c in raw.split(',') if c.strip()]
        if not codes:
            return jsonify({"code": 1, "msg": "codes required", "data": {}}), 400
        codes = codes[:120]
        try:
            days = int(request.args.get('days', 7))
        except (TypeError, ValueError):
            days = 7
        days = min(max(1, days), 60)
        fn = deps.get('fetch_range_change') or _fallback_range_change
        data = fn(codes, days)
        return jsonify({"code": 0, "msg": "ok", "data": data or {},
                        "days": days, "ts": int(time.time())})

    @market_bp.route('/api/kline')
    def api_kline():
        """获取单只标的 K 线数据。"""
        symbol = request.args.get('symbol', '')
        days = int(request.args.get('days', 30))
        if not symbol:
            return jsonify({"code": 1, "msg": "symbol required"}), 400
        data = get_kline(symbol, days)
        return jsonify({"code": 0, "msg": "ok", "data": data, "ts": int(time.time())})

    @market_bp.route('/api/kline/chips')
    def api_kline_chips():
        """筹码分布（成本分布）：仿东财右侧红绿横向柱 + 四个统计口径。

        流通股本按「当前流通市值 / 现价」近似（腾讯 qt 串 44 = 流通市值），
        拿不到流通市值的标的（贵金属/美股/京东积存金）返回 ok=False，前端隐藏。
        """
        symbol = (request.args.get('symbol') or '').strip()
        if not symbol:
            return jsonify({"code": 1, "msg": "symbol required"}), 400
        try:
            days = min(max(int(request.args.get('days', 250)), 30), 1000)
        except Exception:
            days = 250
        cache_key = f'kline_chips_{symbol}_{days}'
        fresh, _ = cache_get(cache_key, ttl=300)
        if fresh is not None:
            return jsonify({"code": 0, "msg": "ok", "data": fresh})

        from core import chips as chips_mod
        from core.data_service import fetch_tencent_a_share_basic
        bars = get_kline(symbol, days)
        if not bars:
            return jsonify({"code": 0, "msg": "ok", "data": {
                "ok": False, "buckets": [], "stats": None,
                "note": "无日K数据"}})
        price = bars[-1].get("close")
        circ_mc, turnover_rate = None, None
        try:
            basic = fetch_tencent_a_share_basic([symbol]) or {}
            row = basic.get(symbol) or basic.get(symbol.upper()) or {}
            circ_mc = row.get("circ_mc")
            turnover_rate = row.get("turnover_rate")
        except Exception as e:
            print(f"[chips] basic 取失败 {symbol}: {e}")
        free_shares = None
        if circ_mc and price:
            try:
                free_shares = float(circ_mc) / float(price)
            except Exception:
                free_shares = None
        data = chips_mod.compute_chips(bars, free_shares, price=price, lookback=days)
        data["circ_mc"] = circ_mc
        data["turnover_rate"] = turnover_rate
        cache_set(cache_key, data)
        return jsonify({"code": 0, "msg": "ok", "data": data})

    @market_bp.route('/api/stocklist')
    def api_stocklist():
        """获取指定市场股票列表。

        优先读本地 stock_names；为空或 force=1 时再从外部数据源拉取，并写回 DB。
        A 股优先使用 zzshare，失败后回退东方财富分页接口。
        """
        market = request.args.get('market', 'A股')
        force = request.args.get('force', '0') == '1'
        cache_key = f'stocklist_{market}'

        if market == "美股":
            # 美股名册独立存 us_stock_names（13,800+ 只），走服务端搜索而不是整表下发
            from core import us_market as usm
            try:
                limit = min(max(int(request.args.get('limit', 100)), 1), 500)
            except Exception:
                limit = 100
            dbx = get_db()
            try:
                result = usm.search_stocks(dbx, request.args.get('q', ''), limit)
            finally:
                dbx.close()
            return jsonify({"code": 0, "msg": "ok", "data": result})

        if not force:
            fresh, _ = cache_get(cache_key, ttl=3600)
            if fresh is not None:
                return jsonify({"code": 0, "msg": "ok", "data": fresh})

        db = get_db()
        c = db.cursor()
        c.execute("SELECT symbol, name FROM stock_names WHERE market=? ORDER BY symbol", (market,))
        rows = c.fetchall()
        if rows and not force:
            result = [{"symbol": r["symbol"], "name": r["name"]} for r in rows]
            cache_set(cache_key, result)
            db.close()
            return jsonify({"code": 0, "msg": "ok", "data": result, "source": "local_cache"})

        result = []
        if market == "A股":
            result = fetch_zzshare_a_stocks()

        if not result:
            fs_map = {
                "A股": "m:0+t:6,m:0+t:13,m:0+t:80,m:1+t:2,m:1+t:23",
                "港股": "m:128+t:3,m:128+t:4,m:128+t:1,m:128+t:2",
            }
            fs = fs_map.get(market, fs_map["A股"])

            # 东方财富列表接口按页返回；用 seen 去重，避免同一代码重复入库。
            seen = set()
            page = 1
            while True:
                data = fetch_eastmoney(
                    "http://push2.eastmoney.com/api/qt/clist/get",
                    {
                        "pn": page, "pz": 100, "po": 1, "np": 1,
                        "fltt": 2, "invt": 2, "fid": "f12",
                        "fs": fs, "fields": "f12,f14",
                    }
                )
                if not data:
                    break
                inner = data.get("data", {}) or {}
                raw = inner.get("diff", [])
                item_list = list(raw.values()) if isinstance(raw, dict) else (raw or [])
                if not item_list:
                    break
                for item in item_list:
                    sym = item.get("f12", "")
                    name = item.get("f14", "")
                    if sym and name and sym not in seen:
                        result.append({"symbol": sym, "name": name})
                        seen.add(sym)
                total = inner.get("total", 0)
                if len(result) >= total or len(item_list) < 100:
                    break
                page += 1
                time.sleep(0.2)
                if page > 200:
                    break

        if result:
            c.execute("DELETE FROM stock_names WHERE market=?", (market,))
            c.executemany(
                "INSERT OR REPLACE INTO stock_names(symbol, market, name) VALUES(?,?,?)",
                [(r["symbol"], market, r["name"]) for r in result]
            )
            db.commit()
            print(f"[stocklist] saved {len(result)} stocks to DB for market={market}")

        if not result:
            c.execute("SELECT symbol, name FROM stock_names WHERE market=? ORDER BY symbol", (market,))
            rows = c.fetchall()
            result = [{"symbol": r["symbol"], "name": r["name"]} for r in rows]

        cache_set(cache_key, result)
        db.close()
        return jsonify({"code": 0, "msg": "ok", "data": result})

    @market_bp.route('/api/quote/single')
    def api_quote_single():
        """获取单只标的实时行情，外部接口失败时优先返回短期旧缓存。"""
        symbol = request.args.get('symbol', '')
        if not symbol:
            return jsonify({"code": 1, "msg": "symbol required"}), 400

        cache_key = f'single_{symbol}'
        cached, is_stale = cache_get(cache_key, ttl=5, stale_ttl=600)
        if not is_stale and cached is not None:
            return jsonify({"code": 0, "msg": "ok", "data": cached})
        stale_data = cached

        secid = f"1.{symbol}" if symbol.startswith("6") or symbol.startswith("5") else f"0.{symbol}"
        data = fetch_eastmoney(
            "http://push2.eastmoney.com/api/qt/stock/get",
            {
                "secid": secid,
                "fields": "f12,f14,f2,f3,f4,f5,f15,f16,f17,f18",
                "fltt": 2, "invt": 2,
                "ut": "fa5fd1943c7b386f172d6893dbfba10b",
            }
        )
        if not data or not data.get("data"):
            if stale_data is not None:
                return jsonify({"code": 0, "msg": "ok", "data": stale_data, "stale": True})
            return jsonify({"code": 1, "msg": "获取失败"}), 500

        item = data["data"]
        try:
            price = float(item.get("f2", 0) or 0)
            prev = float(item.get("f18", 0) or 0)
            if prev == 0:
                prev = price
            result = {
                "symbol": symbol,
                "name": item.get("f14", ""),
                "price": price,
                "change_pct": float(item.get("f3", 0) or 0),
                "volume": float(item.get("f5", 0) or 0),
                "high": float(item.get("f15", 0) or 0),
                "low": float(item.get("f16", 0) or 0),
                "open": float(item.get("f17", 0) or 0),
                "prev_close": prev,
                "rsi14": 50.0,
                "signal": "hold",
            }
        except (ValueError, TypeError) as exc:
            return jsonify({"code": 1, "msg": str(exc)}), 500

        cache_set(cache_key, result)
        return jsonify({"code": 0, "msg": "ok", "data": result})

    @market_bp.route('/api/kline/intraday')
    def api_kline_intraday():
        """获取最近交易日分钟 K 线（来源：腾讯 ifzq.gtimg.cn）。

        Args:
            symbol (str): 股票代码，如 600519。
            days (int): 天数，1 = 当日分时（m1），2-5 = 多日合并（m5）；默认 1，上限 5。

        Returns:
            JSON: ``{"code": 0, "data": [{"date": "...", "open": ..., "close": ...,
                  "high": ..., "low": ..., "volume": ...}, ...]}``

        Raises:
            400: symbol 为空时返回。
        """
        import re as _re
        symbol = request.args.get('symbol', '')
        days = min(int(request.args.get('days', 1)), 5)
        if not symbol:
            return jsonify({"code": 1, "msg": "symbol required"}), 400

        # 京东积存金（Au9999）没有日K也没有腾讯分钟线，用京东自己的分时序列（跨 2 个交易日）
        if symbol in ('Au9999', 'jd'):
            try:
                from core import gold_service
                return jsonify({"code": 0, "msg": "ok", "data": gold_service.get_jd_intraday()})
            except Exception as e:
                print(f"[intraday 京东积存金] {e}")
                return jsonify({"code": 0, "msg": "ok", "data": []})

        prefix = 'sh' if symbol.startswith(('6', '5', '9')) else 'sz'
        code = f"{prefix}{symbol}"
        # days==1 用 m1（精细），days>1 用 m5（数据量小，5日可覆盖）
        period = 'm1' if days == 1 else 'm5'
        limit = 320 if days == 1 else 320
        var = f"{period}_{code}"
        url = f"https://ifzq.gtimg.cn/appstock/app/kline/mkline"
        import requests as _req
        try:
            r = _req.get(url,
                         params={'param': f'{code},{period},,{limit}', '_var': var},
                         headers={'User-Agent': 'Mozilla/5.0'},
                         timeout=10)
            txt = r.text
        except Exception as e:
            print(f"[intraday] fetch error: {e}")
            return jsonify({"code": 0, "msg": "ok", "data": []})

        m = _re.search(rf'{_re.escape(var)}=(\{{.+\}})', txt, _re.DOTALL)
        if not m:
            return jsonify({"code": 0, "msg": "ok", "data": []})
        import json as _json
        d = _json.loads(m.group(1))
        bars = d.get('data', {}).get(code, {}).get(period, [])
        # 只保留最近 days 个交易日
        seen_days: list = []
        for b in bars:
            day = b[0][:8]
            if day not in seen_days:
                seen_days.append(day)
        keep = set(seen_days[-days:])
        result = []
        for b in bars:
            if b[0][:8] not in keep:
                continue
            ts = b[0]  # yyyyMMddHHmm
            date_str = f"{ts[:4]}-{ts[4:6]}-{ts[6:8]} {ts[8:10]}:{ts[10:12]}:00"
            result.append({
                "date": date_str,
                "open": float(b[1]),
                "close": float(b[2]),
                "high": float(b[3]),
                "low": float(b[4]),
                "volume": float(b[5]),
            })
        return jsonify({"code": 0, "msg": "ok", "data": result})

    return market_bp
