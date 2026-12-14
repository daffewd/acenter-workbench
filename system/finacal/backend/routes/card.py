"""工作台桌面卡片聚合接口（只读）。

`GET /api/card/overview` 一次返回工作台「金融看板」卡片需要的全部数字：

- 上证指数、纳斯达克指数、纽约黄金（COMEX）——现价 + 涨跌幅
- 持仓今日盈亏、今日收益率（口径与 ``/api/holdings`` 完全一致）

为什么单独开一个 blueprint：卡片要同时用到 A 股指数、美股指数、黄金看板、
持仓实时行情四个来源，分属 market_intel / us / gold / portfolio 四套 deps，
哪一个 blueprint 都拿不全。若让工作台主进程连着打四枪（实测 1.2+0.2+0.7+0.4s），
工作台的卡片网格是一次性整体响应的，会把整屏十几张卡一起拖慢 —— 在这里并发
取完再一次性返回。

本接口只读：不写库、不下单。
"""

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

from flask import Blueprint, jsonify, request

# 卡片是「一次性整体响应」，宁可某个指数显示「—」也不能把整张卡拖成降级形态。
# 三个行情源冷启动实测 1.8~3s、偶发重试能到 11s，这里给硬截止。
_QUOTE_DEADLINE = 2.0


def _concurrent(fns, timeout):
    """并发跑若干取数函数，到点就走人 → ``{name: value}``；失败/超时的项不出现。

    🔴 退出时必须 ``shutdown(wait=False)``：``with ThreadPoolExecutor(...)`` 的
    ``__exit__`` 是 ``shutdown(wait=True)``，那样超时等于白设，照样等到底。
    """
    out = {}
    pool = ThreadPoolExecutor(max_workers=max(1, len(fns)))
    try:
        futs = {pool.submit(fn): name for name, fn in fns.items()}
        try:
            for f in as_completed(futs, timeout=timeout):
                try:
                    out[futs[f]] = f.result()
                except Exception:
                    pass
        except Exception:       # concurrent.futures.TimeoutError
            pass
    finally:
        pool.shutdown(wait=False)
    return out


def create_card_blueprint(deps):
    """创建桌面卡片聚合 Blueprint。

    依赖：
        get_db:            返回带 row_factory 的 sqlite3 连接工厂。
        get_indices:       A 股/港股指数行情（data_service.get_indices）。
        us_market:         美股行情模块（us_market.get_indices）。
        gold_service:      黄金看板聚合（gold_service.fetch_gold_dashboard）。
        fetch_sina_quotes: 新浪批量行情 -> {symbol: {price, prev_close, change_pct, name}}。
        trading_utils:     交易日历（latest_trading_day_str）。
    """
    bp = Blueprint('card', __name__)

    get_db = deps['get_db']
    get_indices = deps['get_indices']
    us_market = deps['us_market']
    gold_service = deps['gold_service']
    fetch_sina_quotes = deps['fetch_sina_quotes']
    trading_utils = deps['trading_utils']

    # ── 三个行情源：各自独立、并发取，任一失败只让对应字段为空 ────────────────
    def _asi() -> dict | None:
        """上证指数（000001）。"""
        try:
            for it in get_indices() or []:
                if it.get('symbol') == '000001' and it.get('price'):
                    return {"name": "上证", "price": it["price"],
                            "chg": it.get("change_pct") or 0.0}
        except Exception:
            pass
        return None

    def _nasdaq() -> dict | None:
        """纳斯达克综合指数（IXIC）。"""
        try:
            for it in us_market.get_indices() or []:
                if it.get('symbol') == 'IXIC' and it.get('price'):
                    return {"name": "纳指", "price": it["price"],
                            "chg": it.get("change_pct") or 0.0}
        except Exception:
            pass
        return None

    def _gold() -> dict | None:
        """纽约黄金（COMEX 主力，美元/盎司）。"""
        try:
            dash = gold_service.fetch_gold_dashboard() or {}
            for it in dash.get('comex') or []:
                if it.get('symbol') == 'hf_GC' and it.get('price'):
                    return {"name": "黄金", "price": it["price"],
                            "chg": it.get("change_pct") or 0.0,
                            "unit": it.get("unit") or "美元/盎司"}
        except Exception:
            pass
        return None

    def _em_daily() -> dict | None:
        """东财实盘收益的**每日本地快照**（core/em_store，一天拉一次）。

        卡片只认这份缓存 —— 不实时打东财接口，东财客户端没开也不会让卡片挂掉；
        拿不到（客户端没登录过 / 从没成功建过快照）就返回 None，卡片显示「—」。
        """
        try:
            from core import em_store
            snap, _err = em_store.snapshot()
            if not snap:
                return None
            days = []
            # 卡片柱状图 = 近 30 天（自然日，约 22 个交易日）。东财只给「当月」明细，
            # 月初会只剩几根柱子 → 由 em_store.recent_days 跨月拼接本地快照补齐。
            try:
                days = em_store.recent_days(30, snap=snap)
            except Exception:
                days = []
            total = snap.get('total') or {}
            month = snap.get('month') or {}
            # 月度盈亏序列（卡片柱状图用）：快照里 months 是**全历史**月汇总，
            # 一天只从东财拉一次，零额外请求。只留最近 24 个月，够画图又不会太长。
            months = []
            for m in (snap.get('months') or [])[-24:]:
                if m.get('profit') is not None:
                    months.append({"month": m.get("month"), "profit": m["profit"]})
            # 🔴 盘前 / 非交易日：今天的盈亏还没出（snap['partial']），
            # 卡片要显示的是**最近一个有盈亏的交易日**，别出现「实盘日更 10-27 · —」
            today_p, as_of = snap.get("today_profit"), snap.get("date")
            if today_p is None and days:
                today_p, as_of = days[-1]["profit"], days[-1]["date"]
            return {
                "ok": True,
                "date": as_of,
                "stale": bool(snap.get("stale")),
                "partial": bool(snap.get("partial")),
                "today_profit": today_p,
                "month_profit": month.get("profit_total"),
                "month_rate": month.get("profit_rate_total"),
                "cum_profit": total.get("profit_total"),
                "cum_rate": total.get("profit_rate_total"),
                "start_date": total.get("start_date"),
                "days": days,
                "months": months,
            }
        except Exception:
            return None

    @bp.route('/api/card/overview')
    def api_card_overview():
        """桌面卡片聚合数据（只读）。

        Returns:
            JSON: ``{"code": 0, "msg": "ok", "data": {...}, "ts": ...}``。
            ``asi / nasdaq / gold`` 取不到时为 ``None``，前端显示「—」，
            **不补零** —— 缺数据要看得出来是缺的。
        """
        # 「?t=1」返回各段耗时（排查卡片超时用，默认不返回）
        _t = {}
        _mark = lambda k, v: _t.__setitem__(k, round(v, 3))
        _t0 = time.perf_counter()
        _q = _concurrent({'asi': _asi, 'nasdaq': _nasdaq, 'gold': _gold},
                         _QUOTE_DEADLINE)
        asi, nasdaq, gold = _q.get('asi'), _q.get('nasdaq'), _q.get('gold')
        _mark('quotes', time.perf_counter() - _t0)

        # ── 持仓今日盈亏：口径与 /api/holdings 一致 ──────────────────────────
        # 今日盈亏 = Σ qty × (现价 - 昨收)。昨收取自行情接口的 prev_close，
        # 非交易日拿到的就是最近一个交易日的收盘 —— 周末/节假日看卡片仍是有意义的。
        holdings = []
        total_mv = prev_total = today_profit = 0.0
        try:
            conn = get_db()
            try:
                rows = conn.execute(
                    "SELECT symbol, name, quantity, avg_cost FROM holdings").fetchall()
            finally:
                conn.close()
        except Exception:
            rows = []

        symbols = [r["symbol"] for r in rows]
        quote_map = {}
        if symbols:
            # 同样给截止：拿不到就用成本价顶上（下面 `or cost`），不让整卡降级
            quote_map = _concurrent(
                {'q': lambda: fetch_sina_quotes(symbols)}, _QUOTE_DEADLINE
            ).get('q') or {}
        _mark('holdings_quotes', time.perf_counter() - _t0)

        for r in rows:
            sym = r["symbol"]
            qty = float(r["quantity"] or 0)
            cost = float(r["avg_cost"] or 0)
            q = quote_map.get(sym) or {}
            price = float(q.get("price") or 0) or cost
            prev = float(q.get("prev_close") or 0) or price
            mv = price * qty
            prev_mv = prev * qty
            pnl = mv - prev_mv
            holdings.append({
                "symbol": sym,
                "name": r["name"] or q.get("name") or sym,
                "qty": qty,
                "price": round(price, 3),
                "chg": round(float(q.get("change_pct") or 0), 2),
                "today_pnl": round(pnl, 2),
                "mv": round(mv, 2),
                "has_quote": bool(q.get("price")),
            })
            total_mv += mv
            prev_total += prev_mv
            today_profit += pnl

        # 明细按今日盈亏贡献排序（赚得最多/亏得最多的浮到前面）
        holdings.sort(key=lambda h: -abs(h["today_pnl"]))
        try:
            data_date = trading_utils.latest_trading_day_str()
        except Exception:
            data_date = datetime.now().strftime("%Y-%m-%d")

        _mark('to_data_date', time.perf_counter() - _t0)
        em = _em_daily()
        _mark('em', time.perf_counter() - _t0)

        payload = {
            "code": 0, "msg": "ok",
            "data": {
                "asi": asi,
                "nasdaq": nasdaq,
                "gold": gold,
                "today_profit": round(today_profit, 2),
                "today_pct": round(today_profit / prev_total * 100, 2) if prev_total else 0.0,
                "position_mv": round(total_mv, 2),
                "prev_mv": round(prev_total, 2),
                "data_date": data_date,
                "holdings": holdings,
                "em": em,
            },
            "ts": int(time.time()),
        }
        if request.args.get("t"):
            _mark('total', time.perf_counter() - _t0)
            payload["_t"] = _t
        return jsonify(payload)

    return bp
