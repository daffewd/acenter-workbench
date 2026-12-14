# -*- coding: utf-8 -*-
"""QMT 涨停策略自动买卖 + 权益曲线 + 结构化交易记录。

两种运行模式（backend/data/qmt_strategy_settings.json 的 mode）：

  paper（默认，本地纸面模拟）—— 不依赖 QMT 网关/交易端，7x24 无人值守
    限价撮合全部用本地 qfq_daily：
      ① 成交上一交易日挂出的待买入单，成交价 = 当日【开盘价】
      ② 卖出所有 buy_date < 当日的持仓，成交价 = 当日【收盘价】（T+1 制度）
      ③ 按当日预测 Top-K 挂新的待买入单（写 qmt_pending，次日开盘成交）
      ④ 刷新权益快照（持仓市值 = 当日收盘价）
    为什么「开盘买入」：预测是 D 日收盘后生成的，最早的现实可成交时点是
    D+1 开盘。历史回填数据（2026-07-30）也是用开盘价记的，口径一致。

  live（QMT 真实下单）—— 需要交易端打开 + 网关在线
    市价单走 qmt_client.place_order；网关离线时任务整体跳过。

数据流（两模式共用表）：
  limit_up_predictions (Top-K) → 买入 → qmt_positions/qmt_trades
  T+1 → 卖出 → 配对计算 pnl → qmt_trades/qmt_equity

返回结构对齐 sim.get_limit_up_strategy_detail()，前端可复用 renderSimEquity。
"""
import copy
import json
import os
import threading
import time
from datetime import datetime, timedelta

_HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_PATH = os.path.join(_HERE, "..", "data", "qmt_strategy_settings.json")

# 默认设置：paper 模式 + 5 策略 + 每只按 20% 权益建仓（5 只 = 满仓）
DEFAULT_SETTINGS = {
    "mode": "paper",            # paper | live
    "enabled": True,            # 每日自动任务总开关
    "strategies": ["s1", "s2", "s3", "s4", "s5"],
    "top_k": 5,
    "qty": 100,                 # position_pct=0 时的固定股数（兜底）
    # 单只建仓预算 = 初始资金 × position_pct%。为什么需要它：100 股 × ~20 元
    # 只有 2000 元，占 100 万初始资金 0.2%，策略再好曲线也是水平线 ——
    # 要「看到收益曲线」就必须按预算定仓位，而不是固定 100 股。
    "position_pct": 18.0,
}
_VALID_MODES = ("paper", "live")
_settings_lock = threading.Lock()


def _today_str():
    return datetime.now().strftime("%Y-%m-%d")


def _now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ─────────────────────────────────────────────
# 设置读写
# ─────────────────────────────────────────────

def _sanitize_settings(raw):
    """清洗设置：只接受已知键、合法取值，非法项回退默认。"""
    out = copy.deepcopy(DEFAULT_SETTINGS)
    if not isinstance(raw, dict):
        return out
    mode = str(raw.get("mode") or "").strip().lower()
    if mode in _VALID_MODES:
        out["mode"] = mode
    if "enabled" in raw:
        out["enabled"] = bool(raw["enabled"])
    strat = raw.get("strategies")
    if isinstance(strat, (list, tuple)):
        clean = [str(s).strip() for s in strat if str(s).strip()]
        if clean:
            out["strategies"] = clean
    for key, lo, hi in (("top_k", 1, 50), ("qty", 100, 100000)):
        try:
            val = int(raw.get(key))
        except Exception:
            continue
        if lo <= val <= hi:
            out[key] = val
    try:
        pct = float(raw.get("position_pct"))
        if 0 <= pct <= 100:
            out["position_pct"] = round(pct, 2)
    except Exception:
        pass
    if out["qty"] % 100 != 0:          # A 股最小 100 股一手
        out["qty"] = DEFAULT_SETTINGS["qty"]
    return out


def load_settings():
    """读取策略运行设置（文件缺失/损坏时返回默认值）。"""
    with _settings_lock:
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
        except Exception:
            saved = None
        return _sanitize_settings(saved)


def save_settings(patch):
    """合并写入设置，返回生效值。"""
    with _settings_lock:
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                cur = json.load(f)
        except Exception:
            cur = {}
        if not isinstance(cur, dict):
            cur = {}
        cur.update(patch or {})
        eff = _sanitize_settings(cur)
        try:
            os.makedirs(os.path.dirname(SETTINGS_PATH), exist_ok=True)
            tmp = SETTINGS_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(eff, f, ensure_ascii=False, indent=2)
            os.replace(tmp, SETTINGS_PATH)
        except Exception:
            pass
        return eff


def get_mode():
    """当前运行模式（paper / live）。"""
    return load_settings()["mode"]


# ─────────────────────────────────────────────
# 本地行情（paper 模式撮合 / 离线市值兜底）
# ─────────────────────────────────────────────

def _qfq_close(conn, symbol, date_str):
    """本地前复权收盘价；当日无数据时向前找最近一个交易日。"""
    try:
        c = conn.cursor()
        c.execute("""SELECT close FROM qfq_daily
                     WHERE symbol=? AND date<=? AND close>0
                     ORDER BY date DESC LIMIT 1""", (symbol, date_str))
        row = c.fetchone()
        if row:
            return float(row[0] if not hasattr(row, "keys") else row["close"])
    except Exception:
        pass
    return 0.0


def _qfq_open(conn, symbol, date_str):
    """本地前复权开盘价（严格按当日，不向前找：挂单成交必须用当日真实开盘价）。"""
    try:
        c = conn.cursor()
        c.execute("""SELECT open FROM qfq_daily
                     WHERE symbol=? AND date=? AND open>0 LIMIT 1""",
                  (symbol, date_str))
        row = c.fetchone()
        if row:
            return float(row[0] if not hasattr(row, "keys") else row["open"])
    except Exception:
        pass
    return 0.0


def _qfq_prev_close(conn, symbol, date_str):
    """date_str 之前最近一个交易日的收盘价（判「次日开盘涨幅」的基准）。"""
    try:
        c = conn.cursor()
        c.execute("""SELECT close FROM qfq_daily
                     WHERE symbol=? AND date<? AND close>0
                     ORDER BY date DESC LIMIT 1""", (symbol, date_str))
        row = c.fetchone()
        if row:
            return float(row[0] if not hasattr(row, "keys") else row["close"])
    except Exception:
        pass
    return 0.0


def _limit_pct(symbol):
    """涨停阈值口径（与 limit_up_predictor._get_limit_pct 同源，避免两处漂移）。"""
    try:
        from core import limit_up_predictor as predictor
        return float(predictor._get_limit_pct(str(symbol or "")))
    except Exception:
        return 9.5


def _qfq_closes(conn, symbols, date_str):
    """批量取收盘价（向前找最近交易日），返回 {symbol: price}。"""
    out = {}
    for sym in symbols:
        px = _qfq_close(conn, sym, date_str)
        if px > 0:
            out[sym] = px
    return out


def _last_trade_date(conn, date_str=None):
    """qfq_daily 里 <= date_str 的最近交易日；无数据返回 None。"""
    date_str = date_str or _today_str()
    try:
        c = conn.cursor()
        c.execute("""SELECT MAX(date) FROM qfq_daily
                     WHERE date<=? AND close>0""", (date_str,))
        row = c.fetchone()
        return (row[0] if row else None) or None
    except Exception:
        return None


def _resolve_prices(conn, positions, date_str, qmt_client=None):
    """持仓取价：QMT 实时行情 → 本地 qfq 收盘 → 持仓成本价。

    关键修复：原来只在「抛异常」时兜底，但网关离线时 quotes() 返回的是
    {"ok": False}（不抛异常），于是 position_value 静默保持 0.0 —— 权益曲线
    被压成一条直线。现在把 ok=False 也当作「拿不到价」，逐级回退。

    返回 (prices, sources)：prices={symbol: 价}，sources={symbol: qmt|qfq|cost}
    """
    price_src = {}
    source = {}
    syms = [p["symbol"] for p in positions]

    # 第 1 级：QMT 实时行情（仅 live 且网关在线时有意义）
    if qmt_client and syms:
        try:
            q = qmt_client.quotes(syms)
            if q.get("ok"):
                qd = q.get("data") or {}
                for sym in syms:
                    tick = qd.get(sym) or {}
                    px = float(tick.get("price", 0) or 0)
                    if px > 0:
                        price_src[sym] = px
                        source[sym] = "qmt"
        except Exception:
            pass

    # 第 2 级：本地 qfq 日K 收盘价（离线可用的主路径）
    for sym, px in _qfq_closes(
            conn, [s for s in syms if not price_src.get(s)], date_str).items():
        price_src[sym] = px
        source[sym] = "qfq"

    # 第 3 级：持仓成本价（新股/停牌/数据缺失时的最后兜底）
    prices = {}
    for p in positions:
        sym = p["symbol"]
        if price_src.get(sym):
            prices[sym] = price_src[sym]
        else:
            prices[sym] = float(p.get("buy_price", 0) or 0)
            source[sym] = "cost"
    return prices, source


def _ensure_tables(conn):
    """确保 QMT 策略表存在（与 app.py 建表保持一致）。"""
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS qmt_positions (
        strategy TEXT NOT NULL, symbol TEXT NOT NULL, name TEXT,
        qty INTEGER NOT NULL, buy_price REAL NOT NULL, buy_date TEXT NOT NULL,
        buy_order_id TEXT, predict_date TEXT,
        PRIMARY KEY (strategy, symbol)
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS qmt_trades (
        id INTEGER PRIMARY KEY AUTOINCREMENT, strategy TEXT, trade_date TEXT NOT NULL,
        action TEXT NOT NULL, symbol TEXT NOT NULL, name TEXT,
        price REAL, qty INTEGER, amount REAL, order_id TEXT, status TEXT,
        traded_qty INTEGER, pnl REAL, pnl_pct REAL, cash_after REAL, note TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS qmt_equity (
        strategy TEXT NOT NULL, date TEXT NOT NULL,
        cash REAL, position_value REAL, total_value REAL,
        return_pct REAL, n_positions INTEGER,
        PRIMARY KEY (strategy, date)
    )''')
    # paper 模式待买入挂单：D 日收盘后挂出，D+1 开盘价成交（避免用当日开盘价
    # 去成交「收盘后才知道」的预测，消除未来函数）。
    c.execute('''CREATE TABLE IF NOT EXISTS qmt_pending (
        strategy TEXT NOT NULL, symbol TEXT NOT NULL, name TEXT,
        qty INTEGER NOT NULL, rank INTEGER, score REAL,
        predict_date TEXT, created_date TEXT NOT NULL, mode TEXT DEFAULT 'paper',
        budget REAL,
        PRIMARY KEY (strategy, symbol)
    )''')
    # 旧库补列（幂等）
    for _sql in ("ALTER TABLE qmt_pending ADD COLUMN budget REAL",):
        try:
            c.execute(_sql)
        except Exception:
            pass
    # paper 闭环跑批幂等标记（每天每策略一行，顺带留个可观测的 summary）
    c.execute('''CREATE TABLE IF NOT EXISTS qmt_paper_runs (
        strategy TEXT NOT NULL, date TEXT NOT NULL,
        ran_at TEXT, summary TEXT,
        PRIMARY KEY (strategy, date)
    )''')
    conn.commit()


def _get_init_cash(strategy):
    """各策略初始资金（用于 return_pct 计算）。"""
    return 1000000.0  # QMT 模拟账户默认 100 万


def _insert_trade(conn, strategy, action, symbol, name, price, qty,
                  order_id="", status="submitted", traded_qty=None,
                  pnl=None, pnl_pct=None, cash_after=None, note="",
                  trade_date=None):
    """写一条结构化成交记录。"""
    _ensure_tables(conn)
    c = conn.cursor()
    c.execute("""INSERT INTO qmt_trades
        (strategy, trade_date, action, symbol, name, price, qty, amount,
         order_id, status, traded_qty, pnl, pnl_pct, cash_after, note)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (strategy, trade_date or _today_str(), action, symbol, name,
         float(price or 0), int(qty or 0), float(price or 0) * int(qty or 0),
         str(order_id or ""), status, traded_qty, pnl, pnl_pct,
         cash_after, note))
    conn.commit()
    return c.lastrowid


def _upsert_position(conn, strategy, symbol, name, qty, buy_price,
                     buy_date, buy_order_id="", predict_date=""):
    """新增/更新策略持仓。"""
    _ensure_tables(conn)
    c = conn.cursor()
    c.execute("""INSERT INTO qmt_positions
        (strategy, symbol, name, qty, buy_price, buy_date, buy_order_id, predict_date)
        VALUES (?,?,?,?,?,?,?,?)
        ON CONFLICT(strategy, symbol) DO UPDATE SET
            qty=excluded.qty, buy_price=excluded.buy_price,
            buy_date=excluded.buy_date, buy_order_id=excluded.buy_order_id,
            name=excluded.name, predict_date=excluded.predict_date""",
        (strategy, symbol, name, int(qty), float(buy_price),
         buy_date, str(buy_order_id or ""), predict_date))
    conn.commit()


def _delete_position(conn, strategy, symbol):
    c = conn.cursor()
    c.execute("DELETE FROM qmt_positions WHERE strategy=? AND symbol=?",
              (strategy, symbol))
    conn.commit()


def _get_positions(conn, strategy):
    c = conn.cursor()
    c.execute("""SELECT strategy, symbol, name, qty, buy_price, buy_date,
                 buy_order_id, predict_date
                 FROM qmt_positions WHERE strategy=? ORDER BY buy_date, symbol""",
              (strategy,))
    return [dict(zip([d[0] for d in c.description], r)) for r in c.fetchall()]


# ─────────────────────────────────────────────
# paper 模式待买入挂单
# ─────────────────────────────────────────────

def _get_pending(conn, strategy):
    """待买入挂单（D 日挂出、D+1 开盘成交）。"""
    _ensure_tables(conn)
    c = conn.cursor()
    c.execute("""SELECT strategy, symbol, name, qty, rank, score,
                 predict_date, created_date, budget
                 FROM qmt_pending WHERE strategy=?
                 ORDER BY created_date, rank""", (strategy,))
    return [dict(zip([d[0] for d in c.description], r)) for r in c.fetchall()]


def _upsert_pending(conn, strategy, symbol, name, qty, rank, score,
                    predict_date, created_date, budget=None):
    _ensure_tables(conn)
    c = conn.cursor()
    c.execute("""INSERT INTO qmt_pending
        (strategy, symbol, name, qty, rank, score, predict_date, created_date,
         mode, budget)
        VALUES (?,?,?,?,?,?,?,?,'paper',?)
        ON CONFLICT(strategy, symbol) DO UPDATE SET
            qty=excluded.qty, rank=excluded.rank, score=excluded.score,
            name=excluded.name, predict_date=excluded.predict_date,
            created_date=excluded.created_date, budget=excluded.budget""",
        (strategy, symbol, name, int(qty), int(rank or 0), float(score or 0),
         predict_date, created_date, float(budget) if budget else None))
    conn.commit()


def _size_qty(price, qty=None, budget=None):
    """下单股数。

    给了预算（position_pct 折算的单只预算）就按预算向下取整到 100 股整数倍；
    买不起一手（预算 < 1 手成本）返回 0，调用方应放弃这笔单。
    没给预算则退回固定股数（至少 100 股）。
    """
    try:
        price = float(price or 0)
    except Exception:
        price = 0.0
    if budget and float(budget) > 0 and price > 0:
        return int(float(budget) // (price * 100)) * 100
    return max(int(qty or 100), 100)


def _delete_pending(conn, strategy, symbol):
    c = conn.cursor()
    c.execute("DELETE FROM qmt_pending WHERE strategy=? AND symbol=?",
              (strategy, symbol))
    conn.commit()


def _clear_pending(conn, strategy):
    c = conn.cursor()
    c.execute("DELETE FROM qmt_pending WHERE strategy=?", (strategy,))
    conn.commit()


def _save_equity(conn, strategy, date_str, cash, position_value,
                 total_value, return_pct, n_positions):
    """保存每日权益快照。"""
    _ensure_tables(conn)
    c = conn.cursor()
    c.execute("""INSERT INTO qmt_equity
        (strategy, date, cash, position_value, total_value, return_pct, n_positions)
        VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(strategy, date) DO UPDATE SET
            cash=excluded.cash, position_value=excluded.position_value,
            total_value=excluded.total_value, return_pct=excluded.return_pct,
            n_positions=excluded.n_positions""",
        (strategy, date_str, float(cash or 0), float(position_value or 0),
         float(total_value or 0), float(return_pct or 0), int(n_positions or 0)))
    conn.commit()


def _get_qmt_account(qmt_client):
    """查 QMT 真实账户资金，返回 dict 或 None。"""
    try:
        resp = qmt_client.account()
        if resp.get("ok"):
            return resp.get("data")
    except Exception:
        pass
    return None


def _get_qmt_position(qmt_client, symbol):
    """查 QMT 真实持仓中某只股票的信息（volume/avg_price/profit）。"""
    try:
        resp = qmt_client.positions()
        if not resp.get("ok"):
            return None
        for p in resp.get("data") or []:
            if str(p.get("symbol", "")).split(".")[0] == str(symbol):
                return p
    except Exception:
        pass
    return None


def run_strategy_buy(conn, qmt_client, strategy, predictions,
                     quantity_per_stock=100, predict_date=None,
                     budget_per_stock=None):
    """执行策略买入：对 predictions Top-K 下市价单。

    predictions: list of dict，每项含 symbol/name/rank/close
    budget_per_stock: 单只预算（元）。给了就按「预算 ÷ 预测日收盘价」定股数，
        向下取整到 100 股整数倍；买不起一手直接跳过该只。不给则用固定股数。
    返回 {"n_ok":x, "n_fail":y, "results":[...]}
    """
    if not qmt_client:
        raise RuntimeError("QMT 客户端未配置")
    if quantity_per_stock <= 0 or quantity_per_stock % 100 != 0:
        raise ValueError("下单数量必须是 100 的整数倍")

    # 检查连接
    status = qmt_client.status()
    if not status.get("ok") or not status.get("data", {}).get("connected"):
        raise RuntimeError("QMT 未连接")

    predict_date = predict_date or _today_str()
    buy_date = _today_str()

    # ── 风控副闸门（策略级）：R3 连续亏损 / R4 仓位上限 ──
    # 防御其它调用方（手动买入等）绕过调度主闸门；调度路径已先判，此处二次兜底。
    try:
        from core import risk_guard
        rk_allowed, rk_reason = risk_guard.check_strategy_allowed(
            conn, strategy, buy_date, qmt_client)
        if not rk_allowed:
            raise RuntimeError("风控拦截(%s)" % rk_reason)
    except RuntimeError:
        raise
    except Exception:
        pass

    results = []
    n_ok = 0

    for p in predictions:
        sym = str(p.get("symbol", "")).strip()
        name = p.get("name", "")
        rank = p.get("rank", 0)
        close = float(p.get("close", 0) or 0)
        if not sym:
            continue
        # 按预算定股数（不传预算则用固定股数）；买不起一手直接跳过
        qty = _size_qty(close, qty=quantity_per_stock, budget=budget_per_stock)
        if qty <= 0:
            results.append({"symbol": sym, "name": name, "rank": rank,
                            "ok": False, "order_id": "",
                            "msg": "预算不足一手，跳过"})
            continue
        try:
            # 市价单（对手价最优），price=0 由 QMT 按市价匹配
            order_res = qmt_client.place_order(
                symbol=sym, side="buy", price=0,
                quantity=qty, order_type="market",
            )
            if order_res.get("ok"):
                order_id = order_res.get("data", {}).get("order_id", "")
                _insert_trade(conn, strategy, "BUY", sym, name,
                              price=close, qty=qty,
                              order_id=order_id, status="submitted",
                              note=f"rank={rank} predict={predict_date}",
                              trade_date=buy_date)
                # 持仓记录（buy_price 用预测日收盘价做成本估算，
                # 后续 _refresh_equity 会用 QMT 真实持仓价格校准）
                _upsert_position(conn, strategy, sym, name,
                                 qty, close, buy_date,
                                 order_id, predict_date)
                # R5 滑点监控（仅当回报含真实成交价时记录；市价单通常无，则跳过）
                try:
                    _filled = (order_res.get("data", {}) or {}).get("filled_price")
                    if _filled:
                        from core import risk_guard
                        risk_guard.record_slippage(
                            conn, strategy, sym, close, _filled, trade_id=None)
                except Exception:
                    pass
                results.append({"symbol": sym, "name": name, "rank": rank,
                                "ok": True, "order_id": str(order_id),
                                "msg": "已提交"})
                n_ok += 1
            else:
                err = order_res.get("error", "下单失败")
                _insert_trade(conn, strategy, "BUY", sym, name,
                              price=close, qty=qty,
                              status="failed", note=err, trade_date=buy_date)
                results.append({"symbol": sym, "name": name, "rank": rank,
                                "ok": False, "order_id": "", "msg": err})
        except Exception as e:
            _insert_trade(conn, strategy, "BUY", sym, name,
                          price=close, qty=qty,
                          status="failed", note=str(e), trade_date=buy_date)
            results.append({"symbol": sym, "name": name, "rank": rank,
                            "ok": False, "order_id": "", "msg": str(e)})

    # 买入后立即刷新一次权益快照
    try:
        refresh_equity(conn, qmt_client, strategy)
    except Exception:
        pass

    return {"n_ok": n_ok, "n_fail": len(predictions) - n_ok, "results": results}


def run_strategy_sell(conn, qmt_client, strategy, price_mode="market"):
    """卖出策略的全部持仓。

    price_mode: "market" 市价单 / "limit" 限价单（用最新价）
    返回 {"n_ok":x, "n_fail":y, "results":[...]}
    """
    if not qmt_client:
        raise RuntimeError("QMT 客户端未配置")
    status = qmt_client.status()
    if not status.get("ok") or not status.get("data", {}).get("connected"):
        raise RuntimeError("QMT 未连接")

    positions = _get_positions(conn, strategy)
    if not positions:
        return {"n_ok": 0, "n_fail": 0, "results": [], "msg": "无持仓"}

    sell_date = _today_str()
    results = []
    n_ok = 0

    for pos in positions:
        sym = pos["symbol"]
        name = pos.get("name", "")
        qty = int(pos.get("qty", 0))
        buy_price = float(pos.get("buy_price", 0))
        if qty <= 0:
            continue
        # 记账价 vs 报单价要分开：
        #   order_price——真正发给柜台的价（市价单必须传 0，由 QMT 按对手价撮合）
        #   book_price——只用来算 pnl 的记账价（实时行情 → 本地 qfq 收盘 → 成本价）
        # 原来市价单 sell_price 恒为 0 → effective_sell 退回 buy_price →
        # pnl 恒等于 0，交易记录全是假平局。现在分开处理。
        order_price = 0.0
        book_price = 0.0
        if price_mode == "limit" and qmt_client:
            try:
                q = qmt_client.quotes([sym])
                if q.get("ok"):
                    qd = (q.get("data") or {}).get(sym)
                    if qd:
                        book_price = float(qd.get("price", 0) or 0)
            except Exception:
                pass
            order_price = book_price
        if book_price <= 0:
            book_price = _qfq_close(conn, sym, sell_date)
        try:
            order_res = qmt_client.place_order(
                symbol=sym, side="sell", price=order_price,
                quantity=qty, order_type="market" if price_mode == "market" else "limit",
            )
            if order_res.get("ok"):
                order_id = order_res.get("data", {}).get("order_id", "")
                # 配对计算 pnl：必须有真实记账价，算不出就留 None（不写假 0）
                if book_price > 0 and buy_price > 0:
                    pnl = (book_price - buy_price) * qty
                    pnl_pct = (book_price / buy_price - 1.0) * 100
                else:
                    pnl = None
                    pnl_pct = None
                _insert_trade(conn, strategy, "SELL", sym, name,
                              price=book_price or buy_price, qty=qty,
                              order_id=order_id, status="submitted",
                              pnl=round(pnl, 2) if pnl is not None else None,
                              pnl_pct=round(pnl_pct, 3) if pnl_pct is not None else None,
                              note=f"buy@{buy_price} on {pos.get('buy_date','')}",
                              trade_date=sell_date)
                _delete_position(conn, strategy, sym)
                results.append({"symbol": sym, "name": name, "ok": True,
                                "order_id": str(order_id),
                                "pnl": round(pnl, 2) if pnl is not None else None,
                                "pnl_pct": round(pnl_pct, 3) if pnl_pct is not None else None,
                                "msg": "已提交"})
                n_ok += 1
            else:
                err = order_res.get("error", "卖出失败")
                _insert_trade(conn, strategy, "SELL", sym, name,
                              price=book_price, qty=qty,
                              status="failed", note=err, trade_date=sell_date)
                results.append({"symbol": sym, "name": name, "ok": False,
                                "order_id": "", "msg": err})
        except Exception as e:
            _insert_trade(conn, strategy, "SELL", sym, name,
                          price=book_price, qty=qty,
                          status="failed", note=str(e), trade_date=sell_date)
            results.append({"symbol": sym, "name": name, "ok": False,
                            "order_id": "", "msg": str(e)})

    # 卖出后刷新权益快照
    try:
        refresh_equity(conn, qmt_client, strategy)
    except Exception:
        pass

    return {"n_ok": n_ok, "n_fail": len(positions) - n_ok, "results": results}


def refresh_equity(conn, qmt_client, strategy, date_str=None):
    """刷新当日权益快照。

    策略资金独立核算（不复用 QMT 真实账户总资金，避免多策略共享账户互相干扰）：
      - cash: 从 qmt_equity 上一日结转，扣除当日买入/加上当日卖出
      - position_value: 用 QMT 实时持仓市值（按 strategy 持仓过滤）
      - total_value: cash + position_value
    """
    _ensure_tables(conn)
    date_str = date_str or _today_str()
    init_cash = _get_init_cash(strategy)

    # 取上一日结转 cash（若无则用 init_cash）
    c = conn.cursor()
    c.execute("""SELECT cash FROM qmt_equity
                 WHERE strategy=? AND date < ?
                 ORDER BY date DESC LIMIT 1""", (strategy, date_str))
    row = c.fetchone()
    prev_cash = float(row["cash"]) if row else init_cash

    # 当日资金变动：买入扣款、卖出回款
    c.execute("""SELECT action, SUM(amount) AS amt
                 FROM qmt_trades
                 WHERE strategy=? AND trade_date=?
                 GROUP BY action""", (strategy, date_str))
    buy_amount = 0.0
    sell_amount = 0.0
    for r in c.fetchall():
        if r["action"] == "BUY":
            buy_amount = float(r["amt"] or 0)
        elif r["action"] == "SELL":
            sell_amount = float(r["amt"] or 0)
    cash = prev_cash - buy_amount + sell_amount

    # 持仓市值：QMT 实时行情 → 本地 qfq 收盘 → 成本价（三级兜底，离线也能算）
    positions = _get_positions(conn, strategy)
    n_positions = len(positions)
    position_value = 0.0
    price_source = {}
    if positions:
        prices, price_source = _resolve_prices(conn, positions, date_str,
                                               qmt_client)
        for p in positions:
            position_value += int(p["qty"]) * float(prices.get(p["symbol"]) or 0)

    total_value = cash + position_value
    return_pct = (total_value / init_cash - 1.0) * 100 if init_cash > 0 else 0
    _save_equity(conn, strategy, date_str, cash, position_value,
                 total_value, round(return_pct, 3), n_positions)
    return {
        "date": date_str, "cash": round(cash, 2),
        "position_value": round(position_value, 2),
        "total_value": round(total_value, 2),
        "return_pct": round(return_pct, 3), "n_positions": n_positions,
        "price_source": price_source,
    }


# ─────────────────────────────────────────────
# paper 模式：本地撮合的每日闭环
# ─────────────────────────────────────────────

def _paper_ran(conn, strategy, date_str):
    """当日是否已跑过 paper 闭环（幂等标记）。"""
    _ensure_tables(conn)
    c = conn.cursor()
    c.execute("""SELECT 1 FROM qmt_paper_runs
                 WHERE strategy=? AND date=? LIMIT 1""", (strategy, date_str))
    return c.fetchone() is not None


def _avail_cash(conn, strategy, date_str):
    """date_str 当日的期初可用现金 = 上一交易日结转（无历史则初始资金）。

    与 refresh_equity 的结转口径完全一致（都是「date < 当日 的最近一条
    qmt_equity.cash」），否则买入可用额会和权益快照算出的现金对不上。
    """
    _ensure_tables(conn)
    c = conn.cursor()
    c.execute("""SELECT cash FROM qmt_equity
                 WHERE strategy=? AND date<? ORDER BY date DESC LIMIT 1""",
              (strategy, date_str))
    row = c.fetchone()
    if row:
        return float(row[0] if not hasattr(row, "keys") else row["cash"])
    return _get_init_cash(strategy)


def _mark_paper_ran(conn, strategy, date_str, summary):
    _ensure_tables(conn)
    c = conn.cursor()
    c.execute("""INSERT INTO qmt_paper_runs (strategy, date, ran_at, summary)
                 VALUES (?,?,?,?)
                 ON CONFLICT(strategy, date) DO UPDATE SET
                     ran_at=excluded.ran_at, summary=excluded.summary""",
        (strategy, date_str, _now_str(), summary[:500]))
    conn.commit()


def run_paper_daily(conn, strategy, date_str=None, top_k=None, qty=None,
                    qmt_client=None, force=False):
    """paper 模式一个交易日的完整闭环（全用本地 qfq_daily 撮合，无需网关）。

    顺序即语义，不能调换：
      ① 卖出所有 buy_date < 当日 的持仓 → 成交价 = 当日【开盘价】
         （T+1 制度：当日买入的不能当日卖 → 持有恰好 1 个交易日）
      ② 成交「上一交易日及更早」挂出的待买入单 → 成交价 = 当日【开盘价】
         （预测是 D 日收盘后才知道的，最早的现实可成交时点就是 D+1 开盘；
           用当日开盘价去成交当日收盘后生成的预测会引入未来函数）
      ③ 按当日预测 Top-K 挂新的待买入单（写 qmt_pending，次日开盘成交）
      ④ 刷新权益快照（持仓市值按当日收盘价 mark-to-market）

    为什么卖出必须排在买入前面：若反过来（开盘买、收盘后卖），从第 2 个交易日
    起就撞死结——当日开盘要花掉 ~90% 资金买入，而回款要等当日收盘卖掉昨日持仓
    才拿得到，账面现金不够。现实中 A 股卖出资金当日即可用于买入，所以「先卖后
    买」才是可执行的顺序。② 另有现金守卫：真买不起就顺延，不融资。

    幂等：同一 strategy+date 已跑过（qmt_paper_runs 有标记）且 force=False 时直接跳过。
    """
    _ensure_tables(conn)
    st = load_settings()
    top_k = int(top_k or st["top_k"])
    qty = int(qty or st["qty"])
    # 单只建仓预算：按初始资金折算（固定 100 股在 100 万账户上只有 0.2% 仓位，
    # 曲线必然是水平线，看不出策略好坏）
    budget = _get_init_cash(strategy) * float(st.get("position_pct") or 0) / 100.0
    budget = budget or None
    date_str = date_str or _today_str()

    if not force and _paper_ran(conn, strategy, date_str):
        return {"strategy": strategy, "date": date_str, "skipped": True,
                "reason": "当日已跑过"}

    # 交易日校验：qfq 当日必须有数据，否则周末/数据未就绪时不做任何事
    last_td = _last_trade_date(conn, date_str)
    if last_td != date_str:
        return {"strategy": strategy, "date": date_str, "skipped": True,
                "reason": "非交易日或本地日K未就绪（最近交易日 %s）"
                          % (last_td or "无")}

    # ── ① 先卖出（当日【开盘价】，T+1 制度） ──
    # 为什么「卖出排买入前面」且用开盘价，而不是「开盘买、收盘卖」：
    #   若开盘先买、收盘后卖，从第 2 个交易日起必然撞死结——当日开盘要花掉
    #   ~90% 资金买入，但回款要等当日收盘卖掉昨日持仓才拿得到，账面现金不够。
    #   现实中 T+1 制度下「昨日买入的持仓今日开盘即可卖，卖出资金当日可用于
    #   买入」，所以正确顺序是：先按今日开盘价卖掉昨日持仓，再用回款按今日
    #   开盘价买入。持有期仍是恰好 1 个交易日（T 开盘买 → T+1 开盘卖）。
    sold = []
    for pos in _get_positions(conn, strategy):
        sym = pos["symbol"]
        if (pos.get("buy_date") or "") >= date_str:
            continue                                 # 当日买入的，T+1 才能卖
        q = int(pos.get("qty") or 0)
        if q <= 0:
            continue
        px = _qfq_open(conn, sym, date_str)
        if px <= 0:
            continue                                 # 停牌/无开盘价 → 留到下一交易日
        buy = float(pos.get("buy_price") or 0)
        pnl = (px - buy) * q if buy > 0 else None
        pnl_pct = (px / buy - 1.0) * 100 if buy > 0 else None
        _insert_trade(conn, strategy, "SELL", sym, pos.get("name", ""),
                      price=px, qty=q, status="filled", traded_qty=q,
                      pnl=round(pnl, 2) if pnl is not None else None,
                      pnl_pct=round(pnl_pct, 3) if pnl_pct is not None else None,
                      note="paper T+1 sell @open (cost=%s buy_date=%s)" % (
                          buy, pos.get("buy_date", "")),
                      trade_date=date_str)
        _delete_position(conn, strategy, sym)
        sold.append({"symbol": sym, "name": pos.get("name", ""),
                     "price": round(px, 3), "qty": q,
                     "pnl": round(pnl, 2) if pnl is not None else None,
                     "pnl_pct": round(pnl_pct, 3) if pnl_pct is not None else None})

    # ── ② 成交待买入挂单（当日【开盘价】，用 ① 的回款） ──
    # 可用现金 = 上一交易日结转 + ① 的卖出回款（A 股卖出资金当日即可用）
    avail = _avail_cash(conn, strategy, date_str) + sum(
        float(s["price"]) * int(s["qty"]) for s in sold)
    held = {p["symbol"] for p in _get_positions(conn, strategy)}
    filled, waiting, cancelled = [], [], []
    for od in _get_pending(conn, strategy):
        sym = od["symbol"]
        if (od.get("created_date") or "") >= date_str:
            waiting.append(sym)                      # 当日刚挂，等下一个交易日
            continue
        if sym in held:
            _delete_pending(conn, strategy, sym)     # 已持有 → 撤单，不重复建仓
            cancelled.append({"symbol": sym, "msg": "已持有，撤单"})
            continue
        px = _qfq_open(conn, sym, date_str)
        if px <= 0:
            waiting.append(sym)                      # 停牌/无开盘价 → 挂单顺延
            continue
        # 开盘即涨停（一字板/开盘板）→ 排单根本成交不了，撤单不记账。
        # 阈值与预测/验证口径同源（limit_pct - 0.5），避免这边假成交、那边判买不进。
        _pc = _qfq_prev_close(conn, sym, date_str)
        if _pc > 0:
            _gap = (px - _pc) / _pc * 100
            if _gap >= _limit_pct(sym) - 0.5:
                _delete_pending(conn, strategy, sym)
                cancelled.append({"symbol": sym,
                                  "msg": "开盘即涨停（开盘 +%.2f%%），买不进，撤单" % _gap})
                continue
        # 按「实际成交价」定股数：预算 ÷ 开盘价，向下取整到 100 股
        q = _size_qty(px, qty=od.get("qty"), budget=od.get("budget"))
        if q <= 0:
            _delete_pending(conn, strategy, sym)     # 预算买不起一手 → 永久撤单
            cancelled.append({"symbol": sym, "msg": "预算不足一手，撤单"})
            continue
        cost = px * q
        if cost > avail + 1e-6:
            waiting.append(sym)                      # 现金不足 → 顺延（不融资）
            continue
        _insert_trade(conn, strategy, "BUY", sym, od.get("name", ""),
                      price=px, qty=q, status="filled", traded_qty=q,
                      note="paper fill @open rank=%s predict=%s" % (
                          od.get("rank"), od.get("predict_date")),
                      trade_date=date_str)
        _upsert_position(conn, strategy, sym, od.get("name", ""), q, px,
                         date_str, "paper", od.get("predict_date") or "")
        _delete_pending(conn, strategy, sym)
        held.add(sym)
        avail -= cost
        filled.append({"symbol": sym, "name": od.get("name", ""),
                       "price": round(px, 3), "qty": q})

    # ── ③ 挂新的待买入单（当日预测 Top-K，次日开盘成交） ──
    preds = []
    try:
        from core import limit_up_predictor as predictor
        predictor.ensure_tables(conn)
        data = predictor.get_today_predictions(conn, predict_date=date_str,
                                               strategy=strategy)
        preds = (data or {}).get("predictions") or []
        # 剔除 unfillable（连板/封死，次日开盘大概率一字买不进）：不给它们挂单，
        # 观察名单只展示不下单；不足 Top-K 宁缺毋滥。
        preds = predictor.orderable_preds(preds, top_k)
    except Exception:
        preds = []
    pend_now = {o["symbol"] for o in _get_pending(conn, strategy)}
    placed = []
    for p in preds:
        sym = str(p.get("symbol") or "").strip()
        if not sym or sym in held or sym in pend_now:
            continue
        # 挂单只锁定「预算」；真正股数在次日开盘成交时按开盘价定（更准）。
        # 这里用当日收盘价算个参考股数给前端展示。
        ref_px = float(p.get("close") or 0) or _qfq_close(conn, sym, date_str)
        ref_qty = _size_qty(ref_px, qty=qty, budget=budget)
        if ref_qty <= 0:
            continue
        _upsert_pending(conn, strategy, sym, p.get("name", ""), ref_qty,
                        p.get("rank", 0), p.get("score", 0), date_str, date_str,
                        budget=budget)
        pend_now.add(sym)
        placed.append({"symbol": sym, "name": p.get("name", ""),
                       "rank": p.get("rank"), "score": p.get("score"),
                       "ref_qty": ref_qty, "ref_price": round(ref_px, 3)})

    # ── ④ 权益快照 ──
    snap = refresh_equity(conn, qmt_client, strategy, date_str)

    _mark_paper_ran(conn, strategy, date_str,
                    "fill=%d sell=%d place=%d total=%.0f" % (
                        len(filled), len(sold), len(placed),
                        snap.get("total_value") or 0))
    return {"strategy": strategy, "date": date_str, "mode": "paper",
            "filled": filled, "sold": sold, "placed": placed,
            "waiting": waiting, "cancelled": cancelled,
            "n_positions": snap.get("n_positions"),
            "cash": snap.get("cash"), "position_value": snap.get("position_value"),
            "total_value": snap.get("total_value"),
            "return_pct": snap.get("return_pct")}


def run_daily(conn, qmt_client, strategy, date_str=None, force=False):
    """按当前设置的模式跑一个交易日的策略任务。

    paper → run_paper_daily（本地撮合，不需要网关）
    live  → 沿用既有的 09:35 买 / 14:55 卖 定时任务，这里只刷新权益快照
            （真实下单不能由「收盘后」的调用点触发，否则等于事后下单）
    """
    mode = get_mode()
    if mode == "paper":
        return run_paper_daily(conn, strategy, date_str=date_str,
                               qmt_client=qmt_client, force=force)
    return {"strategy": strategy, "date": date_str or _today_str(),
            "mode": "live", "skipped": True,
            "reason": "live 模式由 09:35/14:55 定时任务下单"}


def get_strategy_detail(conn, qmt_client, strategy, trade_limit=60):
    """获取策略详情（对齐 sim.get_limit_up_strategy_detail 返回结构）。

    返回:
      {strategy_id, account:{init_cash,cash,position_value,total_value,
       return_pct,n_positions,top_k},
       stats:{n_trades,n_buy,n_sell,closed,wins,losses,win_rate},
       positions:[...], equity:[...], trades:[...]}
    """
    _ensure_tables(conn)
    init_cash = _get_init_cash(strategy)

    # 权益曲线
    c = conn.cursor()
    c.execute("""SELECT date, cash, position_value, total_value, return_pct, n_positions
                 FROM qmt_equity WHERE strategy=? ORDER BY date""", (strategy,))
    equity = [dict(zip([d[0] for d in c.description], r)) for r in c.fetchall()]
    # 补今日快照（若今日未刷新）
    today = _today_str()
    if not equity or equity[-1]["date"] < today:
        try:
            snap = refresh_equity(conn, qmt_client, strategy, today)
            if not equity or equity[-1]["date"] != today:
                equity.append(snap)
        except Exception:
            pass

    # 交易记录
    c.execute("""SELECT trade_date, action, symbol, name, price, qty, amount,
                 order_id, status, traded_qty, pnl, pnl_pct, cash_after, note
                 FROM qmt_trades WHERE strategy=? ORDER BY id DESC LIMIT ?""",
              (strategy, int(trade_limit)))
    trades_raw = [dict(zip([d[0] for d in c.description], r)) for r in c.fetchall()]
    # 统计
    c.execute("""SELECT
        COUNT(*) AS n_trades,
        SUM(CASE WHEN action='BUY' THEN 1 ELSE 0 END) AS n_buy,
        SUM(CASE WHEN action='SELL' THEN 1 ELSE 0 END) AS n_sell,
        SUM(CASE WHEN action='SELL' AND pnl IS NOT NULL THEN 1 ELSE 0 END) AS closed,
        SUM(CASE WHEN action='SELL' AND pnl>0 THEN 1 ELSE 0 END) AS wins
        FROM qmt_trades WHERE strategy=?""", (strategy,))
    stat = c.fetchone()
    n_trades = int(stat["n_trades"] or 0)
    n_buy = int(stat["n_buy"] or 0)
    n_sell = int(stat["n_sell"] or 0)
    closed = int(stat["closed"] or 0)
    wins = int(stat["wins"] or 0)
    win_rate = (wins / closed) if closed > 0 else 0.0

    # 持仓
    positions = _get_positions(conn, strategy)
    pending = _get_pending(conn, strategy)

    # 账户汇总
    if equity:
        last_eq = equity[-1]
        cash = float(last_eq.get("cash", 0) or 0)
        position_value = float(last_eq.get("position_value", 0) or 0)
        total_value = float(last_eq.get("total_value", 0) or 0)
        return_pct = float(last_eq.get("return_pct", 0) or 0)
    else:
        cash = init_cash
        position_value = 0.0
        total_value = init_cash
        return_pct = 0.0

    # trades 格式对齐 sim（action 大写、字段名一致）
    trades = [{
        "date": t["trade_date"],
        "action": t["action"].upper(),
        "symbol": t["symbol"],
        "name": t.get("name", ""),
        "price": float(t.get("price") or 0),
        "qty": int(t.get("qty") or 0),
        "amount": float(t.get("amount") or 0),
        "pnl": float(t.get("pnl")) if t.get("pnl") is not None else None,
        "pnl_pct": float(t.get("pnl_pct")) if t.get("pnl_pct") is not None else None,
        "note": t.get("note", ""),
        "order_id": t.get("order_id", ""),
        "status": t.get("status", ""),
    } for t in trades_raw]

    return {
        "strategy_id": strategy,
        "mode": get_mode(),
        "settings": load_settings(),
        "account": {
            "init_cash": init_cash,
            "cash": round(cash, 2),
            "position_value": round(position_value, 2),
            "total_value": round(total_value, 2),
            "return_pct": round(return_pct, 3),
            "n_positions": len(positions),
            "top_k": 5,
        },
        "stats": {
            "n_trades": n_trades,
            "n_buy": n_buy,
            "n_sell": n_sell,
            "closed": closed,
            "wins": wins,
            "losses": closed - wins,
            "win_rate": round(win_rate, 4),
        },
        "positions": [{
            "symbol": p["symbol"],
            "name": p.get("name", ""),
            "qty": int(p["qty"]),
            "buy_price": float(p["buy_price"]),
            "buy_date": p.get("buy_date", ""),
            "predict_date": p.get("predict_date", ""),
        } for p in positions],
        "pending": [{
            "symbol": p["symbol"],
            "name": p.get("name", ""),
            "qty": int(p.get("qty") or 0),
            "rank": int(p.get("rank") or 0),
            "score": float(p.get("score") or 0),
            "predict_date": p.get("predict_date", ""),
            "created_date": p.get("created_date", ""),
        } for p in pending],
        "equity": [{
            "date": e["date"],
            "cash": float(e.get("cash") or 0),
            "position_value": float(e.get("position_value") or 0),
            "total_value": float(e.get("total_value") or 0),
            "return_pct": float(e.get("return_pct") or 0),
            "n": int(e.get("n_positions") or 0),
        } for e in equity],
        "trades": trades,
    }


def reset_strategy(conn, strategy):
    """清空策略的所有持仓、交易、权益记录（含挂单与跑批标记）。"""
    _ensure_tables(conn)
    c = conn.cursor()
    c.execute("DELETE FROM qmt_positions WHERE strategy=?", (strategy,))
    c.execute("DELETE FROM qmt_trades WHERE strategy=?", (strategy,))
    c.execute("DELETE FROM qmt_equity WHERE strategy=?", (strategy,))
    c.execute("DELETE FROM qmt_pending WHERE strategy=?", (strategy,))
    c.execute("DELETE FROM qmt_paper_runs WHERE strategy=?", (strategy,))
    conn.commit()
    return True
