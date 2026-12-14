"""持仓与交易路由。

包含以下接口：
- /api/holdings          手工录入持仓的增删查（含实时估值）
- /api/holdings/calendar 持仓历史每日净值/盈亏日历
- /api/cash              可用资金查询与更新
- /api/positions         从交易流水计算的当前仓位（旧版）
- /api/transactions      交易流水记录查询
- /api/trade             模拟买入/卖出（含手续费/印花税计算）

所有数据库操作通过依赖注入传入，不直接导入 app.py。
"""

import sqlite3
import time
from datetime import datetime, timedelta

from flask import Blueprint, jsonify, request


def create_portfolio_blueprint(deps):
    """创建持仓与交易 Blueprint。

    依赖：
        get_db:            返回带 row_factory 的 sqlite3 连接工厂。
        fetch_sina_quotes: fetch_sina_quotes(symbols) -> dict。
        db_path:           SQLite 文件路径，用于非交易日直连 qfq_store。
        trading_utils:     含 is_trading_day / last_trading_day / list_trading_days。
    """
    portfolio_bp = Blueprint('portfolio', __name__)

    get_db = deps['get_db']
    fetch_sina_quotes = deps['fetch_sina_quotes']
    db_path = deps['db_path']
    trading_utils = deps['trading_utils']

    @portfolio_bp.route('/api/holdings', methods=['GET', 'POST', 'DELETE'])
    def api_holdings():
        """手工录入持仓 CRUD（模拟实盘）。

        - GET：返回持仓列表，含实时价/市值/盈亏/今日盈亏；非交易日从 qfq_daily 取收盘价。
        - POST：{symbol, quantity, avg_cost, name?} upsert；name 缺省时从 stock_names 或行情补全。
        - DELETE：?symbol=xxx 删除单条。
        """
        conn = get_db()
        c = conn.cursor()

        if request.method == 'POST':
            body = request.get_json(silent=True) or {}
            symbol = (body.get('symbol') or '').strip()
            try:
                quantity = float(body.get('quantity') or 0)
                avg_cost = float(body.get('avg_cost') or 0)
            except (TypeError, ValueError):
                conn.close()
                return jsonify({"code": 1, "msg": "quantity/avg_cost invalid"}), 400
            if not symbol or quantity <= 0 or avg_cost <= 0:
                conn.close()
                return jsonify({"code": 1, "msg": "symbol/quantity/avg_cost required"}), 400
            name = (body.get('name') or '').strip()
            if not name:
                try:
                    c.execute("SELECT name FROM stock_names WHERE symbol=?", (symbol,))
                    r = c.fetchone()
                    if r:
                        name = r["name"]
                except Exception:
                    pass
                if not name:
                    # 实时拉一次行情拿名字（覆盖 ETF）
                    try:
                        qm = fetch_sina_quotes([symbol])
                        if symbol in qm:
                            name = qm[symbol].get('name', '') or symbol
                    except Exception:
                        pass
            name = name or symbol
            c.execute(
                "INSERT OR REPLACE INTO holdings(symbol, name, quantity, avg_cost, updated_at) "
                "VALUES(?,?,?,?,CURRENT_TIMESTAMP)",
                (symbol, name, quantity, avg_cost)
            )
            conn.commit()
            conn.close()
            return jsonify({"code": 0, "msg": "ok",
                            "data": {"symbol": symbol, "name": name,
                                     "quantity": quantity, "avg_cost": avg_cost}})

        if request.method == 'DELETE':
            symbol = (request.args.get('symbol') or '').strip()
            if not symbol:
                conn.close()
                return jsonify({"code": 1, "msg": "symbol required"}), 400
            c.execute("DELETE FROM holdings WHERE symbol=?", (symbol,))
            conn.commit()
            conn.close()
            return jsonify({"code": 0, "msg": "ok"})

        # GET
        today_dt = datetime.now().date()
        is_trade = trading_utils.is_trading_day(today_dt)
        if not is_trade:
            last_td = trading_utils.last_trading_day(today_dt)
            data_date = last_td.strftime("%Y%m%d") if last_td else datetime.now().strftime("%Y%m%d")
        else:
            data_date = today_dt.strftime("%Y%m%d")

        c.execute("SELECT * FROM holdings ORDER BY symbol")
        rows = c.fetchall()
        c.execute("SELECT virtual_cash FROM user_config WHERE id=1")
        cfg = c.fetchone()
        cash = float(cfg["virtual_cash"]) if cfg else 0.0
        conn.close()

        symbols = [r["symbol"] for r in rows]

        if not is_trade:
            # 非交易日：从 qfq_daily 取最近交易日收盘价估值
            import core.qfq_store as qfq_store
            conn2 = sqlite3.connect(db_path, timeout=10)
            try:
                quote_map = {}
                for sym in symbols:
                    bars = qfq_store.load_bars(conn2, sym, end=data_date)
                    if bars:
                        last = bars[-1]
                        quote_map[sym] = {
                            "price": last["close"],
                            "name": "",
                            "change_pct": last.get("pct_chg") or 0,
                        }
            finally:
                conn2.close()
        else:
            quote_map = fetch_sina_quotes(symbols) if symbols else {}

        holdings = []
        total_mv = 0.0
        total_cost = 0.0
        today_profit = 0.0
        for r in rows:
            sym = r["symbol"]
            qty = float(r["quantity"])
            cost = float(r["avg_cost"])
            q = quote_map.get(sym) or {}
            price = float(q.get('price') or 0) or cost
            mv = price * qty
            cost_amt = cost * qty
            profit = mv - cost_amt
            profit_pct = (profit / cost_amt * 100) if cost_amt > 0 else 0
            change_pct = float(q.get('change_pct') or 0)
            # 今日盈亏：mv - 昨日市值（昨日市值 = mv / (1 + change_pct/100)）
            if change_pct != -100:
                prev_mv = mv / (1 + change_pct / 100) if change_pct != 0 else mv
                today_pnl = mv - prev_mv
            else:
                today_pnl = 0
            holdings.append({
                "symbol": sym,
                "name": r["name"] or (q.get('name') or sym),
                "quantity": qty,
                "avg_cost": round(cost, 4),
                "current_price": round(price, 4),
                "market_value": round(mv, 2),
                "profit": round(profit, 2),
                "profit_pct": round(profit_pct, 2),
                "change_pct": change_pct,
                "today_pnl": round(today_pnl, 2),
            })
            total_mv += mv
            total_cost += cost_amt
            today_profit += today_pnl

        total_profit = total_mv - total_cost
        total_assets = cash + total_mv
        return jsonify({
            "code": 0, "msg": "ok",
            "data": {
                "holdings": holdings,
                "total_market_value": round(total_mv, 2),
                "total_cost": round(total_cost, 2),
                "total_profit": round(total_profit, 2),
                "total_profit_pct": round(total_profit / total_cost * 100, 2) if total_cost > 0 else 0,
                "today_profit": round(today_profit, 2),
                "cash": round(cash, 2),
                "total_assets": round(total_assets, 2),
                "is_trading_day": is_trade,
                "data_date": data_date,
            },
            "ts": int(time.time()),
        })

    @portfolio_bp.route('/api/holdings/calendar', methods=['GET'])
    def api_holdings_calendar():
        """持仓历史每日净值/盈亏日历。

        Query: months（默认 3）
        Returns: {days: [{date, total_assets, day_pnl, each_holding}], summary}
        """
        months = int(request.args.get('months', 3))
        end_date = datetime.now().strftime('%Y%m%d')
        start_date = (datetime.now() - timedelta(days=months * 31)).strftime('%Y%m%d')

        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT * FROM holdings ORDER BY symbol")
        holdings = [(r["symbol"], r["name"], float(r["quantity"]), float(r["avg_cost"])) for r in c.fetchall()]
        c.execute("SELECT virtual_cash FROM user_config WHERE id=1")
        cfg = c.fetchone()
        cash = float(cfg["virtual_cash"]) if cfg else 0.0
        conn.close()

        if not holdings:
            return jsonify({"code": 0, "msg": "ok", "data": {"days": [], "summary": {}}})

        # 一次区间查询把所有持仓的收盘价读进来，再按日期取「当日或之前最近一根」。
        # 原实现对每个交易日、每只持仓各调一次 load_bars（读全部历史），
        # 3 个月 × 10 只 ≈ 600 次全历史扫描，实测 3.6s。
        from bisect import bisect_right

        start_day = datetime.strptime(start_date, "%Y%m%d").date()
        end_day = datetime.strptime(end_date, "%Y%m%d").date()
        conn2 = sqlite3.connect(db_path, timeout=10)
        try:
            trading_days = trading_utils.list_trading_days(start_day, end_day)
            fetch_start = (start_day - timedelta(days=90)).strftime("%Y-%m-%d")
            syms = [h[0] for h in holdings]
            closes = {}                      # sym -> ([date...], [close...])
            cur2 = conn2.cursor()
            cur2.execute(
                "SELECT symbol, date, close FROM qfq_daily "
                "WHERE symbol IN (%s) AND date>=? AND date<=? ORDER BY symbol, date"
                % ",".join("?" * len(syms)),
                syms + [fetch_start, end_day.strftime("%Y-%m-%d")],
            )
            for sym, d, close in cur2.fetchall():
                slot = closes.setdefault(sym, ([], []))
                slot[0].append(d)
                slot[1].append(close)

            days = []
            prev_assets = None
            for td in trading_days:
                td_str = td.strftime("%Y%m%d")
                td_iso = td.strftime("%Y-%m-%d")
                day_data = {"date": td_str, "total_assets": cash, "day_pnl": 0, "each_holding": []}
                for sym, name, qty, cost in holdings:
                    slot = closes.get(sym)
                    if not slot:
                        continue
                    i = bisect_right(slot[0], td_iso) - 1
                    if i < 0:
                        continue
                    price = slot[1][i]
                    mv = price * qty
                    pnl = mv - cost * qty
                    day_data["total_assets"] += mv
                    day_data["each_holding"].append({
                        "symbol": sym, "name": name,
                        "price": price, "mv": round(mv, 2), "pnl": round(pnl, 2),
                    })
                if prev_assets is not None:
                    day_data["day_pnl"] = round(day_data["total_assets"] - prev_assets, 2)
                prev_assets = day_data["total_assets"]
                days.append(day_data)
        finally:
            conn2.close()

        if days:
            assets = [d["total_assets"] for d in days]
            summary = {"start": days[0]["date"], "end": days[-1]["date"],
                       "max": round(max(assets), 2), "min": round(min(assets), 2)}
        else:
            summary = {}
        return jsonify({"code": 0, "msg": "ok", "data": {"days": days, "summary": summary}})

    @portfolio_bp.route('/api/cash', methods=['GET', 'POST'])
    def api_cash():
        """可用资金查询/更新（持仓页录入用）。"""
        conn = get_db()
        c = conn.cursor()
        if request.method == 'POST':
            body = request.get_json(silent=True) or {}
            try:
                cash = float(body.get('cash'))
            except (TypeError, ValueError):
                conn.close()
                return jsonify({"code": 1, "msg": "cash invalid"}), 400
            if cash < 0:
                conn.close()
                return jsonify({"code": 1, "msg": "cash must be >= 0"}), 400
            c.execute("INSERT OR IGNORE INTO user_config(id) VALUES(1)")
            c.execute("UPDATE user_config SET virtual_cash=?, updated_at=CURRENT_TIMESTAMP WHERE id=1", (cash,))
            conn.commit()
            conn.close()
            return jsonify({"code": 0, "msg": "ok", "data": {"cash": cash}})

        c.execute("SELECT virtual_cash FROM user_config WHERE id=1")
        cfg = c.fetchone()
        conn.close()
        cash = float(cfg["virtual_cash"]) if cfg else 0.0
        return jsonify({"code": 0, "msg": "ok", "data": {"cash": cash}})

    @portfolio_bp.route('/api/positions')
    def api_positions():
        """从交易流水计算当前持仓（旧版，不含实时估值）。"""
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT * FROM transactions ORDER BY date")
        rows = c.fetchall()
        c.execute("SELECT virtual_cash FROM user_config WHERE id=1")
        cfg = c.fetchone()
        cash = cfg["virtual_cash"] if cfg else 1000000
        conn.close()

        pos = {}
        for row in rows:
            sym = row["symbol"]
            if sym not in pos:
                pos[sym] = {"name": row["name"], "qty": 0, "total_cost": 0}
            p = pos[sym]
            if row["side"] == "buy":
                p["total_cost"] += row["price"] * row["quantity"] + row["fee"]
                p["qty"] += row["quantity"]
            else:
                avg = p["total_cost"] / p["qty"] if p["qty"] > 0 else row["price"]
                p["total_cost"] -= avg * row["quantity"]
                p["qty"] -= row["quantity"]

        positions = []
        total_mv = 0
        total_cost = 0
        for sym, p in pos.items():
            if p["qty"] <= 0:
                continue
            avg_cost = p["total_cost"] / p["qty"]
            positions.append({
                "symbol": sym, "name": p["name"],
                "quantity": p["qty"],
                "avg_cost": round(avg_cost, 2),
                "current_price": avg_cost,
                "market_value": 0, "profit": 0, "profit_pct": 0,
            })
            total_cost += p["total_cost"]

        total_assets = cash + total_mv
        return jsonify({
            "code": 0, "msg": "ok",
            "data": {
                "positions": positions,
                "total_market_value": total_mv,
                "cash": cash,
                "total_assets": total_assets,
                "total_profit": total_assets - 1000000,
                "total_profit_pct": (total_assets - 1000000) / 1000000 * 100,
            },
            "ts": int(time.time()),
        })

    @portfolio_bp.route('/api/transactions')
    def api_transactions():
        """历史交易记录，按 id 倒序返回。"""
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT * FROM transactions ORDER BY id DESC")
        rows = c.fetchall()
        conn.close()
        data = [dict(row) for row in rows]
        return jsonify({"code": 0, "msg": "ok", "data": data, "ts": int(time.time())})

    @portfolio_bp.route('/api/trade', methods=['POST'])
    def api_trade():
        """模拟买入/卖出。

        Body: {symbol, side, price, quantity, date}
        手续费：佣金 0.03%，卖出额外印花税 0.1%，单边最低 5 元不作强制（与原逻辑一致）。
        """
        req = request.get_json() or {}
        symbol = req.get('symbol', '')
        side = req.get('side', '')
        price = float(req.get('price', 0))
        quantity = float(req.get('quantity', 0))
        date = req.get('date', '')

        if not symbol or side not in ('buy', 'sell') or price <= 0 or quantity <= 0:
            return jsonify({"code": 1, "msg": "invalid params"}), 400

        amt = price * quantity
        comm = amt * 0.0003
        stamp = amt * 0.001 if side == 'sell' else 0
        fee = round(comm + stamp, 2)

        conn = get_db()
        c = conn.cursor()

        c.execute("SELECT name FROM watchlist WHERE symbol=?", (symbol,))
        row = c.fetchone()
        name = row["name"] if row else symbol

        c.execute("SELECT virtual_cash FROM user_config WHERE id=1")
        cfg = c.fetchone()
        cash = cfg["virtual_cash"] if cfg else 1000000

        if side == 'buy':
            if cash < amt + fee:
                conn.close()
                return jsonify({"code": 1, "msg": f"现金不足，需要{amt+fee}，可用{cash}"}), 400
            cash -= (amt + fee)
        else:
            cash += (amt - fee)

        c.execute(
            "INSERT INTO transactions(symbol, name, side, price, quantity, date, fee) VALUES(?,?,?,?,?,?,?)",
            (symbol, name, side, price, quantity, date, fee)
        )
        c.execute("UPDATE user_config SET virtual_cash=? WHERE id=1", (cash,))
        conn.commit()
        conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": {"id": c.lastrowid, "fee": fee, "cash_after": cash}})

    return portfolio_bp
