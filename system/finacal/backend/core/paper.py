#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""模拟实盘账户：手工下单、持仓联动、净值追踪。

与 core/sim.py（策略自动模拟）和 routes/portfolio.py（简单交易记录）物理隔离，
走独立 paper_* 表。下单时联动 paper_positions，卖出时计算实现盈亏并写入
paper_trades.pnl/pnl_pct（结构化字段，避免 sim_trades.note 字符串解析胜率的 hack）。

费用模型与 routes/portfolio.py 保持一致：
  - 佣金：成交额 * 0.0003
  - 印花税：卖出额外 0.001
"""

from datetime import datetime

DEFAULT_INIT_CASH = 1_000_000.0   # 100 万元起始资金（模拟实盘额度）


def ensure_tables(conn):
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS paper_account (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            init_cash REAL NOT NULL,
            cash REAL NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS paper_positions (
            symbol TEXT PRIMARY KEY,
            name TEXT,
            qty INTEGER NOT NULL DEFAULT 0,
            avg_cost REAL NOT NULL DEFAULT 0,
            buy_date TEXT,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS paper_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            trade_date TEXT NOT NULL,
            action TEXT NOT NULL,           -- buy / sell
            symbol TEXT NOT NULL,
            name TEXT,
            price REAL NOT NULL,
            qty INTEGER NOT NULL,
            amount REAL NOT NULL,
            fee REAL NOT NULL DEFAULT 0,
            pnl REAL,                       -- 卖出时写入实现盈亏；买入为 NULL
            pnl_pct REAL,                   -- 卖出时写入盈亏百分比
            cash_after REAL,
            synced INTEGER NOT NULL DEFAULT 0,    -- 是否已同步到 QMT 实盘
            qmt_order_id TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_paper_trades_date ON paper_trades(trade_date)')
    c.execute('''
        CREATE TABLE IF NOT EXISTS paper_equity (
            date TEXT PRIMARY KEY,
            cash REAL NOT NULL,
            position_value REAL NOT NULL,
            total_value REAL NOT NULL,
            return_pct REAL NOT NULL,
            n_positions INTEGER DEFAULT 0
        )
    ''')
    # 初始化账户（仅一次）
    c.execute("SELECT id FROM paper_account WHERE id=1")
    if not c.fetchone():
        c.execute(
            "INSERT INTO paper_account(id, init_cash, cash) VALUES (1, ?, ?)",
            (DEFAULT_INIT_CASH, DEFAULT_INIT_CASH),
        )
    conn.commit()


# ─────────────────────────────────────────────
# 账户
# ─────────────────────────────────────────────
def get_account(conn):
    c = conn.cursor()
    c.execute("SELECT init_cash, cash FROM paper_account WHERE id=1")
    r = c.fetchone()
    if not r:
        return None
    return {"init_cash": float(r[0]), "cash": float(r[1])}


def reset_account(conn, init_cash=None):
    """清空持仓和交易记录，重置账户资金。"""
    c = conn.cursor()
    cur = get_account(conn) or {"init_cash": DEFAULT_INIT_CASH}
    new_cash = float(init_cash) if init_cash is not None else cur["init_cash"]
    c.execute("DELETE FROM paper_positions")
    c.execute("DELETE FROM paper_trades")
    c.execute("DELETE FROM paper_equity")
    c.execute(
        "UPDATE paper_account SET init_cash=?, cash=?, updated_at=CURRENT_TIMESTAMP WHERE id=1",
        (new_cash, new_cash),
    )
    conn.commit()
    return get_account(conn)


# ─────────────────────────────────────────────
# 下单（核心）
# ─────────────────────────────────────────────
def calc_fee(amount, side):
    """A 股交易费用：佣金 0.03% + 卖出印花税 0.1%。"""
    comm = amount * 0.0003
    stamp = amount * 0.001 if side == 'sell' else 0
    return round(comm + stamp, 2)


def place_order(conn, symbol, name, side, price, quantity, trade_date=None):
    """下单：联动 paper_positions，写入 paper_trades。

    Args:
        side: 'buy' or 'sell'
        price: 成交单价
        quantity: 股数（必须为 100 的整数倍，调用方负责校验）
        trade_date: 交易日期 YYYY-MM-DD，None 则用当日

    Returns:
        {ok, trade_id, fee, cash_after, pnl?}
    """
    if side not in ('buy', 'sell'):
        return {"ok": False, "msg": "side 必须是 buy/sell"}
    if price <= 0 or quantity <= 0:
        return {"ok": False, "msg": "价格/数量必须为正"}
    if quantity % 100 != 0:
        return {"ok": False, "msg": "A 股必须按 100 股整数倍下单"}

    trade_date = trade_date or datetime.now().strftime("%Y-%m-%d")
    amount = price * quantity
    fee = calc_fee(amount, side)
    acc = get_account(conn)
    if not acc:
        return {"ok": False, "msg": "账户未初始化"}

    c = conn.cursor()
    # 查现有持仓
    c.execute("SELECT qty, avg_cost, buy_date FROM paper_positions WHERE symbol=?", (symbol,))
    row = c.fetchone()
    pnl = None
    pnl_pct = None

    if side == 'buy':
        need = amount + fee
        if acc["cash"] < need:
            return {"ok": False, "msg": f"现金不足，需要 {need:.2f}，可用 {acc['cash']:.2f}"}
        new_cash = acc["cash"] - need
        if row:
            old_qty, old_cost, buy_date = row
            new_qty = old_qty + quantity
            new_cost = (old_cost * old_qty + price * quantity) / new_qty
            c.execute(
                "UPDATE paper_positions SET qty=?, avg_cost=?, updated_at=CURRENT_TIMESTAMP WHERE symbol=?",
                (new_qty, new_cost, symbol),
            )
        else:
            c.execute(
                "INSERT OR REPLACE INTO paper_positions(symbol, name, qty, avg_cost, buy_date, updated_at) "
                "VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)",
                (symbol, name, quantity, price, trade_date),
            )
    else:  # sell
        if not row:
            return {"ok": False, "msg": f"无 {symbol} 持仓，无法卖出"}
        old_qty, old_cost, buy_date = row
        if old_qty < quantity:
            return {"ok": False, "msg": f"持仓不足，当前 {old_qty} 股，欲卖 {quantity} 股"}
        new_cash = acc["cash"] + (amount - fee)
        pnl = (price - old_cost) * quantity - fee
        pnl_pct = (price - old_cost) / old_cost * 100 if old_cost > 0 else 0
        new_qty = old_qty - quantity
        if new_qty == 0:
            c.execute("DELETE FROM paper_positions WHERE symbol=?", (symbol,))
        else:
            c.execute(
                "UPDATE paper_positions SET qty=?, updated_at=CURRENT_TIMESTAMP WHERE symbol=?",
                (new_qty, symbol),
            )

    c.execute(
        "INSERT INTO paper_trades(trade_date, action, symbol, name, price, qty, amount, fee, pnl, pnl_pct, cash_after) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (trade_date, side, symbol, name, price, quantity, amount, fee, pnl, pnl_pct, new_cash),
    )
    trade_id = c.lastrowid
    c.execute("UPDATE paper_account SET cash=?, updated_at=CURRENT_TIMESTAMP WHERE id=1", (new_cash,))
    conn.commit()

    # 写入当日权益快照
    record_equity(conn, trade_date)

    result = {
        "ok": True, "trade_id": trade_id, "fee": fee,
        "cash_after": round(new_cash, 2),
    }
    if pnl is not None:
        result["pnl"] = round(pnl, 2)
        result["pnl_pct"] = round(pnl_pct, 3)
    return result


# ─────────────────────────────────────────────
# 权益快照
# ─────────────────────────────────────────────
def record_equity(conn, date_str, price_lookup=None):
    """记录指定日期权益快照。price_lookup(symbol)->price 用于持仓估值。"""
    acc = get_account(conn)
    c = conn.cursor()
    c.execute("SELECT symbol, qty, avg_cost FROM paper_positions")
    pos_value = 0.0
    n_pos = 0
    for sym, qty, cost in c.fetchall():
        n_pos += 1
        px = price_lookup(sym) if price_lookup else None
        px = px if (px and px > 0) else cost
        pos_value += px * qty
    total = acc["cash"] + pos_value
    ret = (total / acc["init_cash"] - 1.0) * 100.0 if acc["init_cash"] > 0 else 0.0
    c.execute(
        "INSERT OR REPLACE INTO paper_equity(date, cash, position_value, total_value, return_pct, n_positions) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (date_str, acc["cash"], pos_value, total, ret, n_pos),
    )
    conn.commit()
    return {"cash": acc["cash"], "position_value": pos_value,
            "total_value": total, "return_pct": ret, "n_positions": n_pos}


# ─────────────────────────────────────────────
# 概况查询
# ─────────────────────────────────────────────
def get_summary(conn, price_lookup=None, equity_days=90, trade_limit=50):
    """账户概况：资金 / 持仓 / 净值 / 交易记录 / 统计。"""
    acc = get_account(conn)
    c = conn.cursor()

    # 持仓
    c.execute("SELECT symbol, name, qty, avg_cost, buy_date FROM paper_positions ORDER BY updated_at DESC")
    positions_raw = c.fetchall()
    positions = []
    pos_value = 0.0
    for sym, name, qty, cost, buy_date in positions_raw:
        px = price_lookup(sym) if price_lookup else None
        px = px if (px and px > 0) else cost
        mv = px * qty
        pos_value += mv
        pnl = (px - cost) * qty
        positions.append({
            "symbol": sym, "name": name, "qty": qty,
            "avg_cost": cost, "current_price": px,
            "market_value": round(mv, 2),
            "pnl": round(pnl, 2),
            "pnl_pct": round((px - cost) / cost * 100, 3) if cost > 0 else 0,
            "buy_date": buy_date,
        })
    total = acc["cash"] + pos_value
    ret_pct = (total / acc["init_cash"] - 1.0) * 100.0 if acc["init_cash"] > 0 else 0.0

    # 净值曲线
    c.execute(
        "SELECT date, cash, position_value, total_value, return_pct, n_positions "
        "FROM paper_equity ORDER BY date DESC LIMIT ?", (equity_days,),
    )
    equity = [{"date": r[0], "cash": round(r[1], 2),
               "position_value": round(r[2], 2),
               "total_value": round(r[3], 2),
               "return_pct": round(r[4], 3), "n": r[5]}
              for r in c.fetchall()][::-1]

    # 交易记录
    c.execute(
        "SELECT id, trade_date, action, symbol, name, price, qty, amount, fee, pnl, pnl_pct, cash_after, synced, qmt_order_id "
        "FROM paper_trades ORDER BY id DESC LIMIT ?", (trade_limit,),
    )
    trades = []
    for r in c.fetchall():
        trades.append({
            "id": r[0], "date": r[1], "action": r[2], "symbol": r[3], "name": r[4],
            "price": r[5], "qty": r[6], "amount": round(r[7], 2), "fee": r[8],
            "pnl": round(r[9], 2) if r[9] is not None else None,
            "pnl_pct": round(r[10], 3) if r[10] is not None else None,
            "cash_after": round(r[11] or 0, 2),
            "synced": bool(r[12]), "qmt_order_id": r[13],
        })

    # 统计：结构化字段计算胜率（不再用字符串解析）
    c.execute(
        "SELECT COUNT(*), SUM(CASE WHEN action='buy' THEN 1 ELSE 0 END), "
        "       SUM(CASE WHEN action='sell' THEN 1 ELSE 0 END), "
        "       SUM(CASE WHEN action='sell' AND pnl>0 THEN 1 ELSE 0 END), "
        "       SUM(CASE WHEN action='sell' AND pnl<0 THEN 1 ELSE 0 END), "
        "       SUM(CASE WHEN action='sell' THEN pnl ELSE 0 END) "
        "FROM paper_trades"
    )
    cnt = c.fetchone()
    n_total = cnt[0] or 0
    n_buy = cnt[1] or 0
    n_sell = cnt[2] or 0
    wins = cnt[3] or 0
    losses = cnt[4] or 0
    realized_pnl = cnt[5] or 0
    closed = wins + losses

    # 最大回撤（基于净值曲线）
    max_dd = 0.0
    if equity:
        peak = equity[0]["total_value"]
        for e in equity:
            if e["total_value"] > peak:
                peak = e["total_value"]
            dd = (peak - e["total_value"]) / peak * 100 if peak > 0 else 0
            if dd > max_dd:
                max_dd = dd

    return {
        "account": {
            "init_cash": acc["init_cash"], "cash": round(acc["cash"], 2),
            "position_value": round(pos_value, 2),
            "total_value": round(total, 2),
            "return_pct": round(ret_pct, 3),
            "n_positions": len(positions),
        },
        "stats": {
            "n_trades": n_total, "n_buy": n_buy, "n_sell": n_sell,
            "closed": closed, "wins": wins, "losses": losses,
            "win_rate": round(wins / closed, 4) if closed else 0,
            "realized_pnl": round(realized_pnl, 2),
            "max_drawdown": round(max_dd, 3),
        },
        "positions": positions,
        "equity": equity,
        "trades": trades,
    }


# ─────────────────────────────────────────────
# 同步到 QMT 实盘
# ─────────────────────────────────────────────
def mark_synced(conn, trade_id, qmt_order_id):
    """标记某笔模拟单已同步到 QMT 实盘。"""
    c = conn.cursor()
    c.execute(
        "UPDATE paper_trades SET synced=1, qmt_order_id=? WHERE id=?",
        (qmt_order_id, trade_id),
    )
    conn.commit()
