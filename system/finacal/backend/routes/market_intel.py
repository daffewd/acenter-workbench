"""市场情报类路由：信号、涨停板、热门板块、市场温度。

包含以下接口：
- /api/indices    大盘指数
- /api/signals    自选股复合信号（RSI+MACD+MA+主力资金流）批量版
- /api/signal     单只标的复合信号详情
- /api/limit_up   今日涨停板（东方财富涨停股池）
- /api/hot_sectors 今日热门板块（东方财富行业板块涨幅榜）
- /api/market_light A 股市场温度（指数 + 行业宽度 + 涨停热度）
- /api/sectors/meta 动态板块元数据（行业/概念/地域等）
- /api/sectors/aggregate 板块聚合行情与热度
- /api/sectors/constituents 板块成分股明细
- /api/sectors/aux_heat 板块热度辅助因子

上述接口与持仓/策略耦合较低，适合在 Blueprint 化的早期阶段迁出。
所有外部数据源调用和缓存操作均通过依赖注入传入，避免反向引用 app.py。
"""

import json
import os
import time

from flask import Blueprint, jsonify, request


def create_market_intel_blueprint(deps):
    """创建市场情报 Blueprint。

    依赖：
        get_db:              返回带 row_factory 的 sqlite3 连接的工厂函数。
        get_kline:           get_kline(symbol, days) 返回 K 线列表。
        fetch_sina_moneyflow: 拉取新浪主力资金流向数据。
        fetch_eastmoney:     通用东方财富 API 请求函数。
        calc_composite_signal: 计算复合信号 (label, score, breakdown)。
        cache_get:           _cache_get(key, ttl, stale_ttl) 。
        cache_set:           _cache_set(key, value)。
        record_api_call:     _record_api_call(success)。
        requests_session:    requests 模块引用（可为 None 表示不可用）。
    """
    intel_bp = Blueprint('market_intel', __name__)

    get_db = deps['get_db']
    get_kline = deps['get_kline']
    fetch_sina_moneyflow = deps['fetch_sina_moneyflow']
    fetch_eastmoney = deps['fetch_eastmoney']
    fetch_eastmoney_industry_rank = deps.get('fetch_eastmoney_industry_rank')
    build_market_light_snapshot = deps.get('build_market_light_snapshot')
    build_decision_signal = deps.get('build_decision_signal')
    calc_composite_signal = deps['calc_composite_signal']
    cache_get = deps['cache_get']
    cache_set = deps['cache_set']
    record_api_call = deps['record_api_call']
    requests_mod = deps['requests_session']
    sector_service = deps.get('sector_service')

    get_indices = deps.get('get_indices')

    def _load_limit_up_rows(none_on_fail=False):
        """Internal helper for market-light composition."""
        from datetime import datetime
        today = datetime.now().strftime("%Y%m%d")
        data = fetch_eastmoney(
            "https://push2ex.eastmoney.com/getTopicZTPool",
            {
                "ut": "7eea3edcaed734bea9cbfc24409ed989",
                "dpt": "wz.ztzt",
                "Pageindex": 0,
                "pagesize": 200,
                "sort": "fbt:asc",
                "date": today,
                "_": int(time.time() * 1000),
            }
        )
        if not data or not data.get("data"):
            return None if none_on_fail else []
        pool = data["data"].get("pool") or []
        rows = []
        for it in pool:
            try:
                price = float(it.get("p", 0)) / 1000.0
                chg = float(it.get("zdp", 0))
            except (ValueError, TypeError):
                continue
            fbt_raw = str(it.get("fbt", "")).zfill(6)
            fbt = f"{fbt_raw[0:2]}:{fbt_raw[2:4]}:{fbt_raw[4:6]}" if len(fbt_raw) == 6 else ""
            rows.append({
                "symbol": it.get("c", ""),
                "name": it.get("n", ""),
                "price": price,
                "change_pct": chg,
                "fbt": fbt,
                "open_count": it.get("obt", 0),
                "zbc": it.get("zbc", 0),
                "turnover": float(it.get("amount", 0) or 0),
                "circ_mc": float(it.get("ltsz", 0) or 0),
            })
        return rows

    # 热门板块的落盘快照：东财 clist 断连（2026-11-19 晚实测会直接 reset）时，
    # 至少还能把上一次的榜单摆出来（前端按 msg='stale' + ts 标「截至 … 的数据」）。
    _HOT_SNAP_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                  'data', 'sector_hot_last.json')

    def _read_hot_snapshot():
        try:
            with open(_HOT_SNAP_FILE, encoding='utf-8') as f:
                d = json.load(f)
            rows = d.get('rows') or []
            return (rows or None), float(d.get('ts') or 0)
        except Exception:
            return None, 0.0

    def _write_hot_snapshot(rows):
        try:
            os.makedirs(os.path.dirname(_HOT_SNAP_FILE), exist_ok=True)
            tmp = _HOT_SNAP_FILE + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump({'ts': time.time(), 'rows': rows}, f, ensure_ascii=False)
            os.replace(tmp, _HOT_SNAP_FILE)
        except Exception as e:
            print(f"[hot_sectors] snapshot save failed: {e}")

    def _load_hot_sector_rows(none_on_fail=False):
        if fetch_eastmoney_industry_rank:
            rows = fetch_eastmoney_industry_rank(100)
            if rows:
                return rows
            return None if none_on_fail else []
        return None if none_on_fail else []

    def _build_market_light_cached():
        cache_key = 'market_light_cn'
        cached, is_stale = cache_get(cache_key, ttl=60, stale_ttl=900)
        if not is_stale and cached is not None:
            return cached
        try:
            indices = get_indices() if get_indices else None
        except Exception:
            indices = None
        sectors = _load_hot_sector_rows(none_on_fail=True)
        limit_ups = _load_limit_up_rows(none_on_fail=True)
        data = build_market_light_snapshot(indices, sectors, limit_ups) if build_market_light_snapshot else {}
        cache_set(cache_key, data)
        return data

    @intel_bp.route('/api/indices')
    def api_indices():
        """大盘指数行情（上证/深证/创业板/恒生）。"""
        data = get_indices() if get_indices else []
        return jsonify({"code": 0, "msg": "ok", "data": data or [], "ts": int(time.time())})

    @intel_bp.route('/api/signals')
    def api_signals():
        """批量计算自选清单的复合信号（RSI+MACD+MA+主力资金流）。

        仅 A 股拉资金流；其他市场无对应接口，mf_ratio 置 None。
        """
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT symbol, name, market FROM watchlist WHERE enabled=1")
        watchlist = c.fetchall()
        conn.close()

        results = []
        for row in watchlist:
            try:
                kl = get_kline(row["symbol"], 60)
                if not kl or len(kl) < 30:
                    continue
                closes = [k["close"] for k in kl]
                mf_ratio = None
                if row["market"] == "A股":
                    mf = fetch_sina_moneyflow(row["symbol"])
                    if mf:
                        mf_ratio = mf["r0x_ratio"]
                label, score, breakdown = calc_composite_signal(closes, mf_ratio)
                results.append({
                    "symbol": row["symbol"],
                    "name": row["name"],
                    "market": row["market"],
                    "rsi14": breakdown["rsi"]["value"],
                    "signal": label,
                    "score": score,
                    "breakdown": breakdown,
                })
            except Exception:
                pass
        return jsonify({"code": 0, "msg": "ok", "data": results, "ts": int(time.time())})

    @intel_bp.route('/api/market_light')
    def api_market_light():
        """A 股市场温度：指数、行业上涨宽度、涨停热度综合 0-100 分。"""
        try:
            data = _build_market_light_cached()
            return jsonify({"code": 0, "msg": "ok", "data": data, "ts": int(time.time())})
        except Exception as e:
            return jsonify({"code": 1, "msg": str(e), "data": None}), 500

    @intel_bp.route('/api/signal')
    def api_signal_single():
        """单只标的的复合信号详情（含资金流、MACD、MA 子信号）。

        Query: symbol, market (默认 A股)
        """
        symbol = request.args.get('symbol', '').strip()
        if not symbol:
            return jsonify({"code": 1, "msg": "symbol required"}), 400
        market = request.args.get('market', 'A股')
        try:
            try:
                kl = get_kline(symbol, 60)
            except Exception:
                kl = None
            if not kl or len(kl) < 30:
                return jsonify({"code": 2, "msg": "insufficient kline"}), 200
            closes = [k["close"] for k in kl]
            mf = None
            mf_ratio = None
            if market == "A股":
                mf = fetch_sina_moneyflow(symbol)
                if mf:
                    mf_ratio = mf["r0x_ratio"]
            label, score, breakdown = calc_composite_signal(closes, mf_ratio)
            return jsonify({"code": 0, "msg": "ok", "data": {
                "symbol": symbol,
                "signal": label,
                "score": score,
                "breakdown": breakdown,
                "moneyflow_raw": mf,
            }, "ts": int(time.time())})
        except Exception as e:
            return jsonify({"code": 3, "msg": str(e)}), 200

    @intel_bp.route('/api/decision_signal')
    def api_decision_signal():
        """单只标的标准化决策信号。

        在 /api/signal 的复合分基础上增加 action/confidence/position_hint，
        方便前端、回测和后续报告链路复用。
        """
        if build_decision_signal is None:
            return jsonify({"code": 1, "msg": "decision signal builder unavailable"}), 500
        symbol = request.args.get('symbol', '').strip()
        if not symbol:
            return jsonify({"code": 1, "msg": "symbol required"}), 400
        market = request.args.get('market', 'A股')
        name = request.args.get('name', symbol)
        try:
            kl = get_kline(symbol, 60)
            if not kl or len(kl) < 30:
                return jsonify({"code": 2, "msg": "insufficient kline"}), 200
            closes = [k["close"] for k in kl]
            mf = None
            mf_ratio = None
            if market == "A股":
                mf = fetch_sina_moneyflow(symbol)
                if mf:
                    mf_ratio = mf["r0x_ratio"]
            label, score, breakdown = calc_composite_signal(closes, mf_ratio)
            ml = _build_market_light_cached()
            data = build_decision_signal(symbol, name, market, label, score, breakdown, ml, mf)
            return jsonify({"code": 0, "msg": "ok", "data": data, "ts": int(time.time())})
        except Exception as e:
            return jsonify({"code": 3, "msg": str(e)}), 200

    def _merge_quotes(rows, key='symbol', keep=('symbol', 'name', 'price', 'change_pct')):
        """把「A 股行情表一整行」的字段并进各 tab 的行里。

        涨停股池只给 10 个字段、红利选股器只给它自己那几个，前端就只能各写一套列。
        并进行情字段后，两个 tab 直接复用 A 股那份列定义（标签 / 宽度 / tip /
        格式化 / 排序全一致），用户看到的才是同一张表。

        行情源挂了就原样返回：这几个字段显示「—」也好过整页空掉。
        `keep` 里的字段保留本 tab 自己的口径（涨停价、选股器现价）。
        """
        codes = [r.get(key) for r in rows if r.get(key)]
        if not codes:
            return rows
        try:
            from core.data_service import fetch_quote_rows
            qmap = fetch_quote_rows(codes)
        except Exception as e:
            print(f"[merge quotes] failed: {e}")
            return rows
        if not qmap:
            return rows
        for r in rows:
            q = qmap.get(r.get(key))
            if not q:
                continue
            for k, v in q.items():
                if k in keep and r.get(k) not in (None, ''):
                    continue
                r[k] = v
        return rows

    @intel_bp.route('/api/limit_up')
    def api_limit_up():
        """今日涨停板（A股，东方财富涨停股池）。缓存 60s，最多保留 15 min 过期数据。

        涨停池自带：symbol, name, price, change_pct, fbt(封板时间),
        open_count(开板次数), zbc(连板数), turnover(成交额), circ_mc(流通市值)。
        另外按代码把整行行情（今开/最高/最低/成交量/振幅/换手/量比/PE/市值/市净率）
        并进来，前端才能和 A 股行情表共用同一份列定义。
        """
        cache_key = 'limit_up'
        cached, is_stale = cache_get(cache_key, ttl=60, stale_ttl=900)
        if not is_stale and cached is not None:
            return jsonify({"code": 0, "msg": "ok", "data": cached})
        stale_data = cached

        results = _load_limit_up_rows()
        if not results:
            if stale_data is not None:
                return jsonify({"code": 0, "msg": "stale", "data": stale_data})
            return jsonify({"code": 0, "msg": "ok", "data": []})
        results = _merge_quotes(results, key='symbol',
                                keep=('symbol', 'name', 'price', 'change_pct',
                                      'turnover', 'circ_mc'))
        cache_set(cache_key, results)
        return jsonify({"code": 0, "msg": "ok", "data": results})

    _hot_refresh = {'busy': False}

    @intel_bp.route('/api/hot_sectors')
    def api_hot_sectors():
        """今日热门板块（东方财富行业板块涨幅榜）。缓存 60s，最多保留 15 min 过期数据。

        2026-11-19 晚：东财 clist 被服务端断连后这个接口会拿到空数组，
        前端就把页面画成「暂无板块数据」。三处改动：
          1. 空结果**不写缓存**（原来 cache_set('hot_sectors', []) 会把空表锁 60s）；
          2. 成功时把榜单落盘，之后拉不到就返回这份快照（msg='stale' + ts）；
          3. 返回 ts，前端才能把「抓取时间」显示成数据时间而不是当前时间。
        """
        cache_key = 'hot_sectors'
        cached, is_stale = cache_get(cache_key, ttl=60, stale_ttl=900)
        if not is_stale and cached:
            return jsonify({"code": 0, "msg": "ok", "data": cached})
        stale_data = cached or None

        def _start_refresh():
            if _hot_refresh['busy']:
                return
            _hot_refresh['busy'] = True

            def _refresh():
                try:
                    rows = _load_hot_sector_rows()
                    if rows:
                        rows.sort(key=lambda x: -x['change_pct'])
                        cache_set(cache_key, rows)
                        _write_hot_snapshot(rows)
                except Exception:
                    pass
                finally:
                    _hot_refresh['busy'] = False

            import threading
            threading.Thread(target=_refresh, daemon=True,
                             name='hot-sectors-refresh').start()

        # 有旧数据（内存或落盘快照）就立刻返回，后台刷新。东财 clist 断连时
        # ulist 兜底要 1~4s，不能让「切到热门板块」跟着等；重启后内存缓存为空，
        # 落盘快照同样能顶上。
        if not stale_data:
            snap0, snap_ts0 = _read_hot_snapshot()
            if snap0:
                _start_refresh()
                return jsonify({"code": 0, "msg": "stale", "data": snap0,
                                "ts": int(snap_ts0)})
        if stale_data:
            _start_refresh()
            return jsonify({"code": 0, "msg": "stale", "data": stale_data})

        try:
            results = _load_hot_sector_rows()
        except Exception as e:
            print(f"[hot_sectors] failed: {e}")
            record_api_call(success=False)
            if stale_data:
                return jsonify({"code": 0, "msg": "stale", "data": stale_data})
            snap, snap_ts = _read_hot_snapshot()
            if snap:
                return jsonify({"code": 0, "msg": "stale", "data": snap, "ts": int(snap_ts)})
            return jsonify({"code": 0, "msg": "ok", "data": []})

        if not results:
            if stale_data:
                return jsonify({"code": 0, "msg": "stale", "data": stale_data})
            snap, snap_ts = _read_hot_snapshot()
            if snap:
                return jsonify({"code": 0, "msg": "stale", "data": snap, "ts": int(snap_ts)})
            return jsonify({"code": 0, "msg": "ok", "data": []})

        results.sort(key=lambda x: -x['change_pct'])
        cache_set(cache_key, results)
        _write_hot_snapshot(results)
        return jsonify({"code": 0, "msg": "ok", "data": results, "ts": int(time.time())})

    @intel_bp.route('/api/sectors/meta')
    def api_sector_meta():
        """动态板块元数据清单。

        Query:
            category: all | concept | industry | region
        """
        if sector_service is None:
            return jsonify({"code": 1, "msg": "sector service unavailable"}), 500
        category = request.args.get('category', 'all')
        try:
            return jsonify({"code": 0, "msg": "ok", "data": sector_service.get_sector_meta(category)})
        except Exception as e:
            return jsonify({"code": 1, "msg": str(e), "data": None}), 500

    @intel_bp.route('/api/sectors/aggregate')
    def api_sector_aggregate():
        """板块聚合行情与热度。

        Query:
            category: all | concept | industry | region
            limit:    Top N，默认 120，最多 500
            sort:     heat | turnover | change_pct | net_inflow
        """
        if sector_service is None:
            return jsonify({"code": 1, "msg": "sector service unavailable"}), 500
        category = request.args.get('category', 'all')
        sort_by = request.args.get('sort', 'heat')
        try:
            limit = int(request.args.get('limit', 120))
        except (TypeError, ValueError):
            limit = 120
        try:
            rows = sector_service.get_sector_aggregates(category=category, limit=limit, sort_by=sort_by)
            return jsonify({"code": 0, "msg": "ok", "data": {
                "items": rows,
                "count": len(rows),
                "category": category,
                "sort": sort_by,
                "ts": int(time.time()),
            }})
        except Exception as e:
            return jsonify({"code": 1, "msg": str(e), "data": None}), 500

    @intel_bp.route('/api/sectors/constituents')
    def api_sector_constituents():
        """板块成分股明细。

        Query:
            sector_id: eastmoney:<category>:<BKxxxx>
            limit:     默认 80，最多 300
        """
        if sector_service is None:
            return jsonify({"code": 1, "msg": "sector service unavailable"}), 500
        sector_id = request.args.get('sector_id', '').strip()
        if not sector_id:
            return jsonify({"code": 1, "msg": "sector_id required"}), 400
        try:
            limit = int(request.args.get('limit', 80))
        except (TypeError, ValueError):
            limit = 80
        try:
            data = sector_service.get_constituents(sector_id, limit=limit)
            if data is None:
                return jsonify({"code": 1, "msg": "invalid sector_id"}), 400
            return jsonify({"code": 0, "msg": "ok", "data": data})
        except Exception as e:
            return jsonify({"code": 1, "msg": str(e), "data": None}), 500

    @intel_bp.route('/api/sectors/aux_heat')
    def api_sector_aux_heat():
        """板块热度辅助因子（舆情/资金/宽度/动量的统一出口）。"""
        if sector_service is None:
            return jsonify({"code": 1, "msg": "sector service unavailable"}), 500
        category = request.args.get('category', 'all')
        try:
            limit = int(request.args.get('limit', 200))
        except (TypeError, ValueError):
            limit = 200
        try:
            return jsonify({"code": 0, "msg": "ok", "data": sector_service.get_aux_heat(category, limit)})
        except Exception as e:
            return jsonify({"code": 1, "msg": str(e), "data": None}), 500

    return intel_bp
