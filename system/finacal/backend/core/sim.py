#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模拟策略账户：自动买入推荐 Top K，次日收盘卖出。

策略：
- T 日 15:35（recommendations/run 之后）：将可用现金等权切分给 top_k 只票，按 T 日 close 买入。
- T+1 日 15:35（recommendations/eval/run 之后）：所有未平仓位以 T+1 日 close 卖出。
- 结算后写入 sim_equity 当日权益快照。

收益 = (当前总权益 / 初始资金) - 1
"""

import json
import math
import sqlite3
from datetime import datetime

DEFAULT_INIT_CASH = 100_000.0   # 10 万元起始资金
DEFAULT_TOP_K = 5                # 每日买入前 K 名


def ensure_tables(conn):
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS sim_account (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            init_cash REAL NOT NULL,
            cash REAL NOT NULL,
            top_k INTEGER NOT NULL DEFAULT 5,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS sim_positions (
            symbol TEXT PRIMARY KEY,
            name TEXT,
            qty INTEGER NOT NULL,
            buy_price REAL NOT NULL,
            buy_date TEXT NOT NULL,
            predicted_for TEXT
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS sim_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            trade_date TEXT NOT NULL,
            action TEXT NOT NULL,
            symbol TEXT NOT NULL,
            name TEXT,
            price REAL NOT NULL,
            qty INTEGER NOT NULL,
            amount REAL NOT NULL,
            cash_after REAL,
            note TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_sim_trades_date ON sim_trades(trade_date)')
    # 增量加 pnl/pnl_pct 字段（修复老库仅用 note 字符串解析胜率的 hack）
    try:
        c.execute("ALTER TABLE sim_trades ADD COLUMN pnl REAL")
    except sqlite3.OperationalError:
        pass
    try:
        c.execute("ALTER TABLE sim_trades ADD COLUMN pnl_pct REAL")
    except sqlite3.OperationalError:
        pass
    c.execute('''
        CREATE TABLE IF NOT EXISTS sim_equity (
            date TEXT PRIMARY KEY,
            cash REAL NOT NULL,
            position_value REAL NOT NULL,
            total_value REAL NOT NULL,
            return_pct REAL NOT NULL,
            n_positions INTEGER DEFAULT 0
        )
    ''')
    # 初始化账户（仅插入一次）
    c.execute("SELECT id FROM sim_account WHERE id=1")
    if not c.fetchone():
        c.execute(
            "INSERT INTO sim_account(id, init_cash, cash, top_k) VALUES (1, ?, ?, ?)",
            (DEFAULT_INIT_CASH, DEFAULT_INIT_CASH, DEFAULT_TOP_K),
        )
    conn.commit()


def get_account(conn):
    c = conn.cursor()
    c.execute("SELECT init_cash, cash, top_k FROM sim_account WHERE id=1")
    r = c.fetchone()
    if not r:
        return None
    return {"init_cash": float(r[0]), "cash": float(r[1]), "top_k": int(r[2])}


def reset_account(conn, init_cash=None, top_k=None):
    """清空持仓和交易记录，重置账户。"""
    c = conn.cursor()
    cur = get_account(conn) or {"init_cash": DEFAULT_INIT_CASH, "top_k": DEFAULT_TOP_K}
    new_cash = float(init_cash) if init_cash is not None else cur["init_cash"]
    new_k = int(top_k) if top_k is not None else cur["top_k"]
    c.execute("DELETE FROM sim_positions")
    c.execute("DELETE FROM sim_trades")
    c.execute("DELETE FROM sim_equity")
    c.execute(
        "UPDATE sim_account SET init_cash=?, cash=?, top_k=?, updated_at=CURRENT_TIMESTAMP WHERE id=1",
        (new_cash, new_cash, new_k),
    )
    conn.commit()
    return get_account(conn)


def _record_equity(conn, date_str, price_lookup=None):
    """记录指定日期权益快照。
    price_lookup(symbol) -> price，用于持仓估值；返回 None 时跳过该笔（按买入价估值兜底）。
    """
    acc = get_account(conn)
    c = conn.cursor()
    c.execute("SELECT symbol, qty, buy_price FROM sim_positions")
    pos_value = 0.0
    n_pos = 0
    for sym, qty, bp in c.fetchall():
        n_pos += 1
        px = None
        if price_lookup:
            px = price_lookup(sym)
        pos_value += (px if (px and px > 0) else bp) * qty
    total = acc["cash"] + pos_value
    ret = (total / acc["init_cash"] - 1.0) * 100.0 if acc["init_cash"] > 0 else 0.0
    c.execute('''INSERT OR REPLACE INTO sim_equity
                 (date, cash, position_value, total_value, return_pct, n_positions)
                 VALUES (?, ?, ?, ?, ?, ?)''',
              (date_str, acc["cash"], pos_value, total, ret, n_pos))
    conn.commit()
    return {"cash": acc["cash"], "position_value": pos_value,
            "total_value": total, "return_pct": ret, "n_positions": n_pos}


def buy_recommendations(conn, rec_date, predicted_for, recs):
    """T 日按 close 等权买入 top_k。
    recs: list[{symbol,name,price,...}]，已按 score 排序。
    返回执行报告。"""
    acc = get_account(conn)
    if not acc:
        return {"ok": False, "msg": "账户未初始化"}
    top_k = acc["top_k"]
    picks = [r for r in recs if (r.get("price") or 0) > 0][:top_k]
    if not picks:
        return {"ok": False, "msg": "无可买推荐"}

    c = conn.cursor()
    # 已持仓的票本次跳过（避免双倍买入）
    c.execute("SELECT symbol FROM sim_positions")
    held = {r[0] for r in c.fetchall()}
    picks = [p for p in picks if p["symbol"] not in held]
    if not picks:
        return {"ok": False, "msg": "推荐已全部在持仓中"}

    cash_per = acc["cash"] / len(picks)
    executed = []
    cash = acc["cash"]
    for p in picks:
        price = float(p["price"])
        # 100 股一手；价格过高时可能买不起
        qty = int(cash_per / price / 100) * 100
        if qty <= 0:
            continue
        amount = price * qty
        if amount > cash:
            continue
        cash -= amount
        c.execute('''INSERT OR REPLACE INTO sim_positions
                     (symbol, name, qty, buy_price, buy_date, predicted_for)
                     VALUES (?, ?, ?, ?, ?, ?)''',
                  (p["symbol"], p.get("name"), qty, price, rec_date, predicted_for))
        c.execute('''INSERT INTO sim_trades
                     (trade_date, action, symbol, name, price, qty, amount, cash_after, note)
                     VALUES (?, 'BUY', ?, ?, ?, ?, ?, ?, ?)''',
                  (rec_date, p["symbol"], p.get("name"), price, qty, amount, cash,
                   f"推荐T+1={predicted_for}"))
        executed.append({"symbol": p["symbol"], "name": p.get("name"),
                         "price": price, "qty": qty, "amount": round(amount, 2)})
    c.execute("UPDATE sim_account SET cash=?, updated_at=CURRENT_TIMESTAMP WHERE id=1", (cash,))
    conn.commit()
    # 写入当日权益（按买入价估值，因为还在 T 日收盘）
    _record_equity(conn, rec_date, price_lookup=None)
    return {"ok": True, "rec_date": rec_date, "predicted_for": predicted_for,
            "n_executed": len(executed), "trades": executed,
            "cash_left": round(cash, 2)}


def sell_all_positions(conn, sell_date):
    """T+1 日按 daily_snapshot 当日 close 全平仓。
    snapshot 缺失时用买入价 + 0 收益处理（不卖出，留待下次）。"""
    c = conn.cursor()
    c.execute("SELECT symbol, name, qty, buy_price, buy_date FROM sim_positions")
    positions = c.fetchall()
    if not positions:
        # 仍记录当日权益（净现金）
        _record_equity(conn, sell_date, price_lookup=None)
        return {"ok": True, "msg": "无持仓", "n_sold": 0}

    syms = [p[0] for p in positions]
    close_map = {}
    BATCH = 500
    for i in range(0, len(syms), BATCH):
        batch = syms[i:i + BATCH]
        ph = ",".join(["?"] * len(batch))
        c.execute(f"SELECT symbol, close FROM daily_snapshot WHERE date=? AND symbol IN ({ph})",
                  (sell_date, *batch))
        for r in c.fetchall():
            close_map[r[0]] = r[1]

    acc = get_account(conn)
    cash = acc["cash"]
    sold = []
    skipped = []
    for sym, name, qty, bp, bd in positions:
        px = close_map.get(sym)
        if px is None or px <= 0:
            skipped.append(sym)
            continue
        amount = px * qty
        cash += amount
        pnl = (px - bp) * qty
        pnl_pct = (px - bp) / bp * 100 if bp > 0 else 0
        c.execute("DELETE FROM sim_positions WHERE symbol=?", (sym,))
        c.execute('''INSERT INTO sim_trades
                     (trade_date, action, symbol, name, price, qty, amount, cash_after, note, pnl, pnl_pct)
                     VALUES (?, 'SELL', ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                  (sell_date, sym, name, px, qty, amount, cash,
                   f"建仓 {bd}@{bp:.3f} 盈亏{pnl:+.2f}({pnl_pct:+.2f}%)",
                   round(pnl, 2), round(pnl_pct, 3)))
        sold.append({"symbol": sym, "name": name, "buy_price": bp,
                     "sell_price": px, "qty": qty, "pnl": round(pnl, 2),
                     "pnl_pct": round(pnl_pct, 3)})
    c.execute("UPDATE sim_account SET cash=?, updated_at=CURRENT_TIMESTAMP WHERE id=1", (cash,))
    conn.commit()
    _record_equity(conn, sell_date, price_lookup=lambda s: close_map.get(s))
    return {"ok": True, "sell_date": sell_date, "n_sold": len(sold),
            "skipped": skipped, "trades": sold, "cash_after": round(cash, 2)}


def get_summary(conn, equity_days=60, trade_limit=30):
    """账户概况：当前权益 / 持仓 / 收益曲线 / 最近交易。"""
    acc = get_account(conn)
    c = conn.cursor()
    # 持仓（用最新 daily_snapshot 估值）
    c.execute("SELECT symbol, name, qty, buy_price, buy_date, predicted_for FROM sim_positions")
    positions_raw = c.fetchall()
    positions = []
    pos_value = 0.0
    if positions_raw:
        syms = [p[0] for p in positions_raw]
        # 取最近一日 snapshot 的 close
        c.execute("SELECT MAX(date) FROM daily_snapshot")
        last_date_row = c.fetchone()
        last_date = last_date_row[0] if last_date_row else None
        close_map = {}
        if last_date:
            BATCH = 500
            for i in range(0, len(syms), BATCH):
                batch = syms[i:i + BATCH]
                ph = ",".join(["?"] * len(batch))
                c.execute(f"SELECT symbol, close FROM daily_snapshot WHERE date=? AND symbol IN ({ph})",
                          (last_date, *batch))
                for r in c.fetchall():
                    close_map[r[0]] = r[1]
        for sym, name, qty, bp, bd, pf in positions_raw:
            px = close_map.get(sym) or bp
            mv = px * qty
            pos_value += mv
            pnl = (px - bp) * qty
            positions.append({
                "symbol": sym, "name": name, "qty": qty,
                "buy_price": bp, "current_price": px,
                "market_value": round(mv, 2), "pnl": round(pnl, 2),
                "pnl_pct": round((px - bp) / bp * 100, 3) if bp > 0 else 0,
                "buy_date": bd, "predicted_for": pf,
            })
    total = acc["cash"] + pos_value
    ret_pct = (total / acc["init_cash"] - 1.0) * 100.0 if acc["init_cash"] > 0 else 0.0

    # 权益曲线
    c.execute('''SELECT date, cash, position_value, total_value, return_pct, n_positions
                 FROM sim_equity ORDER BY date DESC LIMIT ?''', (equity_days,))
    equity = [{"date": r[0], "cash": round(r[1], 2),
               "position_value": round(r[2], 2),
               "total_value": round(r[3], 2),
               "return_pct": round(r[4], 3),
               "n": r[5]} for r in c.fetchall()][::-1]

    # 最近交易
    c.execute('''SELECT trade_date, action, symbol, name, price, qty, amount, cash_after, note
                 FROM sim_trades ORDER BY id DESC LIMIT ?''', (trade_limit,))
    trades = [{"date": r[0], "action": r[1], "symbol": r[2], "name": r[3],
               "price": r[4], "qty": r[5], "amount": round(r[6], 2),
               "cash_after": round(r[7] or 0, 2), "note": r[8]}
              for r in c.fetchall()]

    # 已实现 / 未实现盈亏统计
    c.execute('''SELECT COUNT(*), SUM(CASE WHEN action='SELL' THEN 1 ELSE 0 END),
                        SUM(CASE WHEN action='BUY' THEN 1 ELSE 0 END)
                 FROM sim_trades''')
    cnt_row = c.fetchone()
    n_total = cnt_row[0] or 0
    n_sell = cnt_row[1] or 0
    n_buy = cnt_row[2] or 0

    # 已平仓的胜率：优先用 pnl 字段（新版），老数据 fallback 到 note 字符串解析
    c.execute('''SELECT COUNT(*), SUM(CASE WHEN pnl>0 THEN 1 ELSE 0 END),
                        SUM(CASE WHEN pnl<0 THEN 1 ELSE 0 END)
                 FROM sim_trades WHERE action='SELL' AND pnl IS NOT NULL''')
    pnl_row = c.fetchone()
    wins = pnl_row[1] or 0
    losses = pnl_row[2] or 0
    # 老数据（pnl 字段为 NULL）回退到 note 字符串解析
    c.execute("SELECT note FROM sim_trades WHERE action='SELL' AND pnl IS NULL")
    for (note,) in c.fetchall():
        if not note:
            continue
        if "盈亏+" in note or "盈亏 +" in note:
            wins += 1
        elif "盈亏-" in note or "盈亏 -" in note:
            losses += 1
    closed = wins + losses

    return {
        "account": {
            "init_cash": acc["init_cash"], "cash": round(acc["cash"], 2),
            "top_k": acc["top_k"],
            "position_value": round(pos_value, 2),
            "total_value": round(total, 2),
            "return_pct": round(ret_pct, 3),
            "n_positions": len(positions),
        },
        "stats": {
            "n_trades": n_total, "n_buy": n_buy, "n_sell": n_sell,
            "closed": closed, "wins": wins, "losses": losses,
            "win_rate": round(wins / closed, 4) if closed else 0,
        },
        "positions": positions,
        "equity": equity,
        "trades": trades,
    }


# ══════════════════════════════════════
# 多策略模拟账户
# ══════════════════════════════════════
def ensure_strategy_sim_tables(conn):
    """确保多策略模拟账户表存在"""
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS strategy_sim_account (
            strategy_id INTEGER PRIMARY KEY,
            init_cash REAL NOT NULL,
            cash REAL NOT NULL,
            top_k INTEGER NOT NULL DEFAULT 5,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS strategy_sim_positions (
            strategy_id INTEGER NOT NULL,
            symbol TEXT NOT NULL,
            name TEXT,
            qty INTEGER NOT NULL,
            buy_price REAL NOT NULL,
            buy_date TEXT NOT NULL,
            predicted_for TEXT,
            PRIMARY KEY(strategy_id, symbol)
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS strategy_sim_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            strategy_id INTEGER NOT NULL,
            trade_date TEXT NOT NULL,
            action TEXT NOT NULL,
            symbol TEXT NOT NULL,
            name TEXT,
            price REAL NOT NULL,
            qty INTEGER NOT NULL,
            amount REAL NOT NULL,
            cash_after REAL,
            note TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_strat_sim_trades_date ON strategy_sim_trades(strategy_id, trade_date)')
    # 增量加 pnl/pnl_pct 字段
    try:
        c.execute("ALTER TABLE strategy_sim_trades ADD COLUMN pnl REAL")
    except sqlite3.OperationalError:
        pass
    try:
        c.execute("ALTER TABLE strategy_sim_trades ADD COLUMN pnl_pct REAL")
    except sqlite3.OperationalError:
        pass
    c.execute('''
        CREATE TABLE IF NOT EXISTS strategy_sim_equity (
            strategy_id INTEGER NOT NULL,
            date TEXT NOT NULL,
            cash REAL NOT NULL,
            position_value REAL NOT NULL,
            total_value REAL NOT NULL,
            return_pct REAL NOT NULL,
            n_positions INTEGER DEFAULT 0,
            PRIMARY KEY(strategy_id, date)
        )
    ''')
    conn.commit()


def get_or_create_strategy_account(conn, strategy_id, init_cash=None, top_k=None):
    """获取或创建策略账户"""
    c = conn.cursor()
    c.execute("SELECT init_cash, cash, top_k FROM strategy_sim_account WHERE strategy_id=?", (strategy_id,))
    r = c.fetchone()
    if r:
        return {"init_cash": float(r[0]), "cash": float(r[1]), "top_k": int(r[2])}
    init = init_cash or DEFAULT_INIT_CASH
    k = top_k or DEFAULT_TOP_K
    c.execute('''INSERT INTO strategy_sim_account(strategy_id, init_cash, cash, top_k)
                 VALUES (?, ?, ?, ?)''', (strategy_id, init, init, k))
    conn.commit()
    return {"init_cash": init, "cash": init, "top_k": k}


def reset_strategy_account(conn, strategy_id, init_cash=None, top_k=None):
    """重置策略账户"""
    c = conn.cursor()
    cur = get_or_create_strategy_account(conn, strategy_id)
    new_cash = float(init_cash) if init_cash is not None else cur["init_cash"]
    new_k = int(top_k) if top_k is not None else cur["top_k"]
    c.execute("DELETE FROM strategy_sim_positions WHERE strategy_id=?", (strategy_id,))
    c.execute("DELETE FROM strategy_sim_trades WHERE strategy_id=?", (strategy_id,))
    c.execute("DELETE FROM strategy_sim_equity WHERE strategy_id=?", (strategy_id,))
    c.execute('''UPDATE strategy_sim_account SET init_cash=?, cash=?, top_k=?, updated_at=CURRENT_TIMESTAMP
                 WHERE strategy_id=?''', (new_cash, new_cash, new_k, strategy_id))
    conn.commit()
    return get_or_create_strategy_account(conn, strategy_id)


def buy_strategy_recommendations(conn, strategy_id, rec_date, predicted_for, recs):
    """按策略买入推荐"""
    acc = get_or_create_strategy_account(conn, strategy_id)
    top_k = acc["top_k"]
    picks = [r for r in recs if (r.get("price") or 0) > 0][:top_k]
    if not picks:
        return {"ok": False, "msg": "无可买推荐"}

    c = conn.cursor()
    c.execute("SELECT symbol FROM strategy_sim_positions WHERE strategy_id=?", (strategy_id,))
    held = {r[0] for r in c.fetchall()}
    picks = [p for p in picks if p["symbol"] not in held]
    if not picks:
        return {"ok": False, "msg": "推荐已全部在持仓中"}

    cash_per = acc["cash"] / len(picks)
    executed = []
    cash = acc["cash"]
    for p in picks:
        price = float(p["price"])
        qty = int(cash_per / price / 100) * 100
        if qty <= 0:
            continue
        amount = price * qty
        if amount > cash:
            continue
        cash -= amount
        c.execute('''INSERT OR REPLACE INTO strategy_sim_positions
                     (strategy_id, symbol, name, qty, buy_price, buy_date, predicted_for)
                     VALUES (?, ?, ?, ?, ?, ?, ?)''',
                  (strategy_id, p["symbol"], p.get("name"), qty, price, rec_date, predicted_for))
        c.execute('''INSERT INTO strategy_sim_trades
                     (strategy_id, trade_date, action, symbol, name, price, qty, amount, cash_after, note)
                     VALUES (?, ?, 'BUY', ?, ?, ?, ?, ?, ?, ?)''',
                  (strategy_id, rec_date, p["symbol"], p.get("name"), price, qty, amount, cash,
                   f"推荐T+1={predicted_for}"))
        executed.append({"symbol": p["symbol"], "name": p.get("name"),
                         "price": price, "qty": qty, "amount": round(amount, 2)})
    c.execute("UPDATE strategy_sim_account SET cash=?, updated_at=CURRENT_TIMESTAMP WHERE strategy_id=?",
              (cash, strategy_id))
    # 记录权益
    _record_strategy_equity(conn, strategy_id, rec_date)
    conn.commit()
    return {"ok": True, "n_executed": len(executed), "trades": executed, "cash_left": round(cash, 2)}


def sell_all_strategy_positions(conn, strategy_id, sell_date):
    """按策略卖出所有持仓"""
    c = conn.cursor()
    c.execute("SELECT symbol, name, qty, buy_price, buy_date FROM strategy_sim_positions WHERE strategy_id=?",
              (strategy_id,))
    positions = c.fetchall()
    if not positions:
        _record_strategy_equity(conn, strategy_id, sell_date)
        return {"ok": True, "msg": "无持仓", "n_sold": 0}

    syms = [p[0] for p in positions]
    close_map = {}
    BATCH = 500
    for i in range(0, len(syms), BATCH):
        batch = syms[i:i + BATCH]
        ph = ",".join(["?"] * len(batch))
        c.execute(f"SELECT symbol, close FROM daily_snapshot WHERE date=? AND symbol IN ({ph})",
                  (sell_date, *batch))
        for r in c.fetchall():
            close_map[r[0]] = r[1]

    acc = get_or_create_strategy_account(conn, strategy_id)
    cash = acc["cash"]
    sold = []
    for sym, name, qty, bp, bd in positions:
        px = close_map.get(sym)
        if px is None or px <= 0:
            continue
        amount = px * qty
        cash += amount
        pnl = (px - bp) * qty
        pnl_pct = (px - bp) / bp * 100 if bp > 0 else 0
        c.execute("DELETE FROM strategy_sim_positions WHERE strategy_id=? AND symbol=?", (strategy_id, sym))
        c.execute('''INSERT INTO strategy_sim_trades
                     (strategy_id, trade_date, action, symbol, name, price, qty, amount, cash_after, note, pnl, pnl_pct)
                     VALUES (?, ?, 'SELL', ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                  (strategy_id, sell_date, sym, name, px, qty, amount, cash,
                   f"建仓{bd}@{bp:.3f} 盈亏{pnl:+.2f}({pnl_pct:+.2f}%)",
                   round(pnl, 2), round(pnl_pct, 3)))
        sold.append({"symbol": sym, "name": name, "buy_price": bp,
                     "sell_price": px, "qty": qty, "pnl": round(pnl, 2), "pnl_pct": round(pnl_pct, 3)})
    c.execute("UPDATE strategy_sim_account SET cash=?, updated_at=CURRENT_TIMESTAMP WHERE strategy_id=?",
              (cash, strategy_id))
    _record_strategy_equity(conn, strategy_id, sell_date, price_lookup=lambda s: close_map.get(s))
    conn.commit()
    return {"ok": True, "n_sold": len(sold), "trades": sold, "cash_after": round(cash, 2)}


def _record_strategy_equity(conn, strategy_id, date_str, price_lookup=None):
    """记录策略权益快照"""
    acc = get_or_create_strategy_account(conn, strategy_id)
    c = conn.cursor()
    c.execute("SELECT symbol, qty, buy_price FROM strategy_sim_positions WHERE strategy_id=?", (strategy_id,))
    pos_value = 0.0
    n_pos = 0
    for sym, qty, bp in c.fetchall():
        n_pos += 1
        px = price_lookup(sym) if price_lookup else None
        px = px if (px and px > 0) else bp
        pos_value += px * qty
    total = acc["cash"] + pos_value
    ret = (total / acc["init_cash"] - 1.0) * 100.0 if acc["init_cash"] > 0 else 0.0
    c.execute('''INSERT OR REPLACE INTO strategy_sim_equity
                 (strategy_id, date, cash, position_value, total_value, return_pct, n_positions)
                 VALUES (?, ?, ?, ?, ?, ?, ?)''',
              (strategy_id, date_str, acc["cash"], pos_value, total, ret, n_pos))


def get_strategy_sim_summary(conn, strategy_id, equity_days=60, trade_limit=30):
    """获取策略模拟账户概况"""
    acc = get_or_create_strategy_account(conn, strategy_id)
    c = conn.cursor()
    
    # 持仓
    c.execute("SELECT symbol, name, qty, buy_price, buy_date, predicted_for FROM strategy_sim_positions WHERE strategy_id=?",
              (strategy_id,))
    positions_raw = c.fetchall()
    positions = []
    pos_value = 0.0
    if positions_raw:
        syms = [p[0] for p in positions_raw]
        c.execute("SELECT MAX(date) FROM daily_snapshot")
        last_date = (c.fetchone() or [None])[0]
        close_map = {}
        if last_date:
            BATCH = 500
            for i in range(0, len(syms), BATCH):
                batch = syms[i:i + BATCH]
                ph = ",".join(["?"] * len(batch))
                c.execute(f"SELECT symbol, close FROM daily_snapshot WHERE date=? AND symbol IN ({ph})",
                          (last_date, *batch))
                for r in c.fetchall():
                    close_map[r[0]] = r[1]
        for sym, name, qty, bp, bd, pf in positions_raw:
            px = close_map.get(sym) or bp
            mv = px * qty
            pos_value += mv
            pnl = (px - bp) * qty
            positions.append({
                "symbol": sym, "name": name, "qty": qty,
                "buy_price": bp, "current_price": px,
                "market_value": round(mv, 2), "pnl": round(pnl, 2),
                "pnl_pct": round((px - bp) / bp * 100, 3) if bp > 0 else 0,
                "buy_date": bd, "predicted_for": pf,
            })
    total = acc["cash"] + pos_value
    ret_pct = (total / acc["init_cash"] - 1.0) * 100.0 if acc["init_cash"] > 0 else 0.0

    # 权益曲线
    c.execute('''SELECT date, cash, position_value, total_value, return_pct, n_positions
                 FROM strategy_sim_equity WHERE strategy_id=? ORDER BY date DESC LIMIT ?''',
              (strategy_id, equity_days))
    equity = [{"date": r[0], "cash": round(r[1], 2), "position_value": round(r[2], 2),
               "total_value": round(r[3], 2), "return_pct": round(r[4], 3), "n": r[5]}
              for r in c.fetchall()][::-1]

    # 交易记录
    c.execute('''SELECT trade_date, action, symbol, name, price, qty, amount, cash_after, note
                 FROM strategy_sim_trades WHERE strategy_id=? ORDER BY id DESC LIMIT ?''',
              (strategy_id, trade_limit))
    trades = [{"date": r[0], "action": r[1], "symbol": r[2], "name": r[3],
               "price": r[4], "qty": r[5], "amount": round(r[6], 2),
               "cash_after": round(r[7] or 0, 2), "note": r[8]} for r in c.fetchall()]

    # 统计
    c.execute('''SELECT COUNT(*), SUM(CASE WHEN action='SELL' THEN 1 ELSE 0 END),
                        SUM(CASE WHEN action='BUY' THEN 1 ELSE 0 END)
                 FROM strategy_sim_trades WHERE strategy_id=?''', (strategy_id,))
    cnt_row = c.fetchone()
    n_total = cnt_row[0] or 0
    n_sell = cnt_row[1] or 0

    # 胜率：优先用 pnl 字段，老数据 fallback 到 note 字符串解析
    c.execute('''SELECT COUNT(*), SUM(CASE WHEN pnl>0 THEN 1 ELSE 0 END),
                        SUM(CASE WHEN pnl<0 THEN 1 ELSE 0 END)
                 FROM strategy_sim_trades WHERE strategy_id=? AND action='SELL' AND pnl IS NOT NULL''',
              (strategy_id,))
    pnl_row = c.fetchone()
    wins = pnl_row[1] or 0
    losses = pnl_row[2] or 0
    c.execute("SELECT note FROM strategy_sim_trades WHERE strategy_id=? AND action='SELL' AND pnl IS NULL",
              (strategy_id,))
    for (note,) in c.fetchall():
        if not note:
            continue
        if "盈亏+" in note or "盈亏 +" in note:
            wins += 1
        elif "盈亏-" in note or "盈亏 -" in note:
            losses += 1
    closed = wins + losses

    return {
        "strategy_id": strategy_id,
        "account": {"init_cash": acc["init_cash"], "cash": round(acc["cash"], 2), "top_k": acc["top_k"],
                    "position_value": round(pos_value, 2), "total_value": round(total, 2),
                    "return_pct": round(ret_pct, 3), "n_positions": len(positions)},
        "stats": {"n_trades": n_total, "n_buy": n_total - n_sell, "n_sell": n_sell,
                  "closed": closed, "wins": wins, "losses": losses,
                  "win_rate": round(wins / closed, 4) if closed else 0},
        "positions": positions,
        "equity": equity,
        "trades": trades,
    }


def _simulate_limit_up_strategy(conn, strategy, init_cash=DEFAULT_INIT_CASH, top_k=DEFAULT_TOP_K):
    """涨停预测策略模拟核心：回放 limit_up_predictions 生成权益曲线 + 交易明细。

    交易模型（贴近模拟实盘）：
      T 日（predict_date）收盘后生成预测 → 按 T 日 close 等权买入 top_k 只
      T+1 日（target_date）收盘全部卖出
    每日权益 = 上一日总权益 × (1 + 当日组合收益率)

    Returns: dict(equity=[...], trades=[...], stats={...}, final_value, ...)
    """
    c = conn.cursor()
    c.execute(
        "SELECT DISTINCT predict_date FROM limit_up_predictions "
        "WHERE strategy=? AND actual_pct IS NOT NULL ORDER BY predict_date",
        (strategy,),
    )
    predict_dates = [r[0] for r in c.fetchall()]

    equity = []
    trades = []
    total_value = init_cash
    n_wins = 0
    n_days = 0
    n_buys = 0
    n_sells = 0
    last_n_positions = 0

    for pd in predict_dates:
        c.execute(
            "SELECT symbol, name, features_json, target_date FROM limit_up_predictions "
            "WHERE strategy=? AND predict_date=? ORDER BY rank LIMIT ?",
            (strategy, pd, top_k),
        )
        rows = c.fetchall()
        if not rows:
            continue

        target_date = rows[0][3]
        if not target_date:
            continue

        # 批量取 target_date 的收盘价（卖出价）
        syms = [r[0] for r in rows]
        ph = ",".join(["?"] * len(syms))
        c.execute(f"SELECT symbol, close FROM qfq_daily WHERE date=? AND symbol IN ({ph})",
                  (target_date, *syms))
        close_map = {r[0]: float(r[1]) for r in c.fetchall() if r[1]}

        # 等权分配：用 T 日总权益按 top_k 等分
        cash_per = total_value / len(syms)
        day_returns = []
        day_pnl = 0.0

        for sym, name, fj, _ in rows:
            feats = json.loads(fj) if fj else {}
            buy_price = feats.get('close', 0)
            sell_price = close_map.get(sym)
            if not (buy_price and buy_price > 0 and sell_price and sell_price > 0):
                continue
            qty = int(cash_per / buy_price / 100) * 100
            if qty <= 0:
                continue
            buy_amount = buy_price * qty
            sell_amount = sell_price * qty
            pnl = sell_amount - buy_amount
            pnl_pct = (sell_price - buy_price) / buy_price * 100
            day_pnl += pnl
            day_returns.append((sell_price - buy_price) / buy_price)

            pd_compact = pd.replace("-", "") if pd else pd
            td_compact = target_date.replace("-", "") if target_date else target_date
            trades.append({
                "date": pd_compact, "action": "BUY", "symbol": sym, "name": name or "",
                "price": round(buy_price, 3), "qty": qty, "amount": round(buy_amount, 2),
                "pnl": None, "pnl_pct": None, "note": f"预测T+1={td_compact}",
            })
            trades.append({
                "date": td_compact, "action": "SELL", "symbol": sym, "name": name or "",
                "price": round(sell_price, 3), "qty": qty, "amount": round(sell_amount, 2),
                "pnl": round(pnl, 2), "pnl_pct": round(pnl_pct, 3),
                "note": f"建仓{pd_compact}@{buy_price:.3f} 盈亏{pnl:+.2f}({pnl_pct:+.2f}%)",
            })
            n_buys += 1
            n_sells += 1

        if not day_returns:
            continue

        portfolio_ret = sum(day_returns) / len(day_returns)
        total_value *= (1 + portfolio_ret)
        return_pct = (total_value / init_cash - 1.0) * 100.0
        last_n_positions = len(day_returns)
        n_days += 1
        if portfolio_ret > 0:
            n_wins += 1

        td_compact = target_date.replace("-", "") if target_date else target_date
        equity.append({
            "date": td_compact,
            "cash": round(total_value, 2),
            "position_value": 0.0,
            "total_value": round(total_value, 2),
            "return_pct": round(return_pct, 3),
            "n": last_n_positions,
        })

    return {
        "equity": equity,
        "trades": trades,
        "final_value": round(total_value, 2),
        "n_days": n_days,
        "n_wins": n_wins,
        "n_buys": n_buys,
        "n_sells": n_sells,
        "last_n_positions": last_n_positions,
    }


def compute_limit_up_equity(conn, strategy, init_cash=DEFAULT_INIT_CASH, top_k=DEFAULT_TOP_K):
    """从 limit_up_predictions 计算策略收益率曲线（轻量，仅返回对比用字段）。"""
    sim = _simulate_limit_up_strategy(conn, strategy, init_cash, top_k)
    if not sim["equity"]:
        return {"strategy_id": strategy, "init_cash": init_cash,
                "total_value": round(init_cash, 2), "return_pct": 0.0,
                "n_positions": 0, "win_rate": 0.0, "equity": []}
    win_rate = sim["n_wins"] / sim["n_days"] if sim["n_days"] > 0 else 0.0
    return {
        "strategy_id": strategy,
        "init_cash": init_cash,
        "total_value": sim["final_value"],
        "return_pct": round((sim["final_value"] / init_cash - 1.0) * 100.0, 3),
        "n_positions": sim["last_n_positions"],
        "win_rate": round(win_rate, 4),
        "equity": sim["equity"],
    }


def get_limit_up_strategy_detail(conn, strategy, init_cash=DEFAULT_INIT_CASH, top_k=DEFAULT_TOP_K, trade_limit=60):
    """获取单个涨停预测策略的模拟实盘详情（仿 sim_account 详情结构）。"""
    sim = _simulate_limit_up_strategy(conn, strategy, init_cash, top_k)
    equity = sim["equity"]
    trades = sim["trades"]
    n_days = sim["n_days"]
    n_wins = sim["n_wins"]
    final_value = sim["final_value"] if equity else init_cash
    return_pct = (final_value / init_cash - 1.0) * 100.0 if equity else 0.0
    win_rate = n_wins / n_days if n_days > 0 else 0.0

    # 交易按时间倒序，取最近 trade_limit 条
    trades_sorted = sorted(trades, key=lambda t: (t["date"], 0 if t["action"] == "BUY" else 1), reverse=True)
    trades_display = trades_sorted[:trade_limit]

    return {
        "strategy_id": strategy,
        "account": {
            "init_cash": init_cash,
            "cash": round(final_value, 2),
            "position_value": 0.0,
            "total_value": round(final_value, 2),
            "return_pct": round(return_pct, 3),
            "n_positions": 0,
            "top_k": top_k,
        },
        "stats": {
            "n_trades": len(trades),
            "n_buy": sim["n_buys"],
            "n_sell": sim["n_sells"],
            "closed": n_days,
            "wins": n_wins,
            "losses": n_days - n_wins,
            "win_rate": round(win_rate, 4),
        },
        "positions": [],
        "equity": equity,
        "trades": trades_display,
    }


def get_all_strategies_summary(conn):
    """获取所有策略的模拟账户收益对比（基于涨停预测 s1-s5 收益率曲线）。"""
    c = conn.cursor()
    c.execute("SELECT DISTINCT strategy FROM limit_up_predictions ORDER BY strategy")
    strategies = [r[0] for r in c.fetchall()]
    return [compute_limit_up_equity(conn, s) for s in strategies]


def backtest_strategy(conn, strategy_id, start_date, end_date):
    """策略历史回测：使用历史推荐数据模拟交易"""
    import core.recommender as recommender
    c = conn.cursor()
    
    # 获取日期范围内的推荐数据
    c.execute('''SELECT DISTINCT date, predicted_for FROM strategy_recommendations
                 WHERE strategy_id=? AND date >= ? AND date <= ?
                 ORDER BY date''', (strategy_id, start_date, end_date))
    dates = c.fetchall()
    if not dates:
        return {"ok": False, "msg": "无推荐数据"}
    
    # 临时创建回测账户
    temp_strategy_id = -strategy_id  # 用负数ID避免与真实账户冲突
    reset_strategy_account(conn, temp_strategy_id, init_cash=100000, top_k=5)
    
    prev_predicted_for = None
    for rec_date, predicted_for in dates:
        # 如果有上一个推荐日的预测日期，先卖出
        if prev_predicted_for:
            sell_all_strategy_positions(conn, temp_strategy_id, predicted_for)
        
        # 获取当日推荐
        c.execute('''SELECT symbol, name, score, base_price FROM strategy_recommendations
                     WHERE strategy_id=? AND date=? ORDER BY rank LIMIT 5''',
                  (strategy_id, rec_date))
        recs = [{"symbol": r[0], "name": r[1], "score": r[2], "price": r[3]} for r in c.fetchall()]
        
        if recs:
            buy_strategy_recommendations(conn, temp_strategy_id, rec_date, predicted_for, recs)
        
        prev_predicted_for = predicted_for
    
    # 最后卖出
    if prev_predicted_for:
        sell_all_strategy_positions(conn, temp_strategy_id, end_date)
    
    # 获取回测结果
    summary = get_strategy_sim_summary(conn, temp_strategy_id, equity_days=365, trade_limit=1000)
    
    # 清理临时账户
    c.execute("DELETE FROM strategy_sim_account WHERE strategy_id=?", (temp_strategy_id,))
    c.execute("DELETE FROM strategy_sim_positions WHERE strategy_id=?", (temp_strategy_id,))
    c.execute("DELETE FROM strategy_sim_trades WHERE strategy_id=?", (temp_strategy_id,))
    c.execute("DELETE FROM strategy_sim_equity WHERE strategy_id=?", (temp_strategy_id,))
    conn.commit()
    
    return {"ok": True, "strategy_id": strategy_id, "start_date": start_date, "end_date": end_date,
            "summary": summary}
