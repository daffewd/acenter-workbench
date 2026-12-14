# -*- coding: utf-8 -*-
"""回填修正 QMT 策略权益曲线（07-30 至今被压成直线的那段）。

背景
----
core/qmt_strategy.refresh_equity 原实现在「网关离线」时不会兜底：
qmt_client.quotes() 此时返回 {"ok": False}（不抛异常），代码只在 except 里
兜底，于是 position_value 静默保持 0.0，total_value 恒等于 cash ——
2026-08-02 起所有行都变成直线。而真实持仓（603221 买入 20.49、现价 33.55）
浮盈完全没体现。

做法
----
不改交易记录，只按「交易记录推导持仓 + 本地前复权收盘价」重算权益：
  每个交易日 D：
    cash(D)          = init_cash - Σ(≤D 的买入额) + Σ(≤D 的卖出额)
    holdings(D)      = 逐笔净额（BUY/SELL，status ∈ filled/submitted）
    position_value(D)= Σ qty × qfq_daily.close(symbol, D)   # 无价则退回该笔买入价
    total_value(D)   = cash + position_value
自校验：cash 应能复现数据库里原本的 993086 / 991983 等值（那些是对的）。

用法
----
  python scripts/fix_qmt_equity.py            # 预演（只打印，不写库）
  python scripts/fix_qmt_equity.py --apply    # 真正写库（先自动建备份表）
"""
import os
import sqlite3
import sys
from datetime import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
_BACKEND = os.path.dirname(_HERE)
DB = os.path.join(_BACKEND, "data", "stock_wealth.db")

INIT_CASH = 1000000.0
POS_STATUS = ("filled", "submitted")


def _connect():
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _trading_days(conn, start, end):
    c = conn.cursor()
    c.execute("""SELECT DISTINCT date FROM qfq_daily
                 WHERE date>=? AND date<=? AND close>0 ORDER BY date""",
              (start, end))
    return [r[0] for r in c.fetchall()]


def _close_map(conn, symbols, date_str):
    """当日各标的收盘价（严格当日，不做前向填充——停牌就用成本价）。"""
    if not symbols:
        return {}
    c = conn.cursor()
    ph = ",".join("?" * len(symbols))
    c.execute("SELECT symbol, close FROM qfq_daily "
              "WHERE date=? AND symbol IN (%s) AND close>0" % ph,
              (date_str, *symbols))
    return {r["symbol"]: float(r["close"]) for r in c.fetchall()}


def _derive(conn, strategy, days):
    """从交易记录推导每日权益。返回 {date: dict}。"""
    c = conn.cursor()
    c.execute("""SELECT id, trade_date, action, symbol, name, price, qty, amount
                 FROM qmt_trades
                 WHERE strategy=? AND status IN (%s)
                 ORDER BY id""" % ",".join("?" * len(POS_STATUS)),
              (strategy, *POS_STATUS))
    trades = [dict(r) for r in c.fetchall()]

    holdings = {}          # symbol -> {"qty": n, "cost": 买入价}
    cash = INIT_CASH
    ti = 0
    out = {}
    for d in days:
        while ti < len(trades) and (trades[ti]["trade_date"] or "") <= d:
            t = trades[ti]
            ti += 1
            sym = t["symbol"]
            qty = int(t["qty"] or 0)
            amt = float(t["amount"] or 0)
            if t["action"] == "BUY":
                cash -= amt
                h = holdings.setdefault(sym, {"qty": 0, "cost": 0.0})
                h["qty"] += qty
                h["cost"] = float(t["price"] or 0) or h["cost"]
                h["name"] = t["name"]
            elif t["action"] == "SELL":
                cash += amt
                h = holdings.get(sym)
                if h:
                    h["qty"] -= qty
                    if h["qty"] <= 0:
                        holdings.pop(sym, None)
        # 市值
        closes = _close_map(conn, list(holdings), d)
        pv = 0.0
        n_pos = 0
        for sym, h in holdings.items():
            if h["qty"] <= 0:
                continue
            px = closes.get(sym) or float(h.get("cost") or 0)
            pv += h["qty"] * px
            n_pos += 1
        total = cash + pv
        out[d] = {
            "cash": round(cash, 4),
            "position_value": round(pv, 4),
            "total_value": round(total, 4),
            "return_pct": round((total / INIT_CASH - 1.0) * 100, 3)
                          if INIT_CASH else 0.0,
            "n_positions": n_pos,
        }
    return out


def main():
    apply = "--apply" in sys.argv
    conn = _connect()
    c = conn.cursor()

    c.execute("SELECT DISTINCT strategy FROM qmt_trades ORDER BY strategy")
    strategies = [r[0] for r in c.fetchall()]
    if not strategies:
        print("没有 qmt_trades 记录，无需回填")
        return

    c.execute("SELECT MIN(trade_date), MAX(trade_date) FROM qmt_trades")
    d0, _ = c.fetchone()
    today = datetime.now().strftime("%Y-%m-%d")
    days = _trading_days(conn, d0, today)
    print("策略: %s" % strategies)
    print("回填交易日: %s ~ %s，共 %d 个交易日\n" % (days[0], days[-1], len(days)))

    # 原值快照（用于对比与自校验）
    before = {}
    c.execute("""SELECT strategy, date, cash, position_value, total_value
                 FROM qmt_equity""")
    for r in c.fetchall():
        before[(r["strategy"], r["date"])] = (r["cash"], r["position_value"],
                                              r["total_value"])

    plan = {}
    for sid in strategies:
        plan[sid] = _derive(conn, sid, days)

    # ── 对比表 ──
    for sid in strategies:
        print("── %s ──" % sid)
        for d in days:
            new = plan[sid][d]
            old = before.get((sid, d))
            if old is None:
                print("  %s  新增      pv=%9.2f total=%10.2f" % (
                    d, new["position_value"], new["total_value"]))
            elif abs(old[1] - new["position_value"]) > 0.01:
                print("  %s  修正  pv %8.2f → %9.2f | total %10.2f → %10.2f"
                      % (d, old[1], new["position_value"],
                         old[2], new["total_value"]))
            else:
                print("  %s  一致      pv=%9.2f total=%10.2f" % (
                    d, new["position_value"], new["total_value"]))
        # 自校验：cash 是否复现原值
        mism = []
        for d in days:
            old = before.get((sid, d))
            if old and abs(old[0] - plan[sid][d]["cash"]) > 0.01:
                mism.append((d, old[0], plan[sid][d]["cash"]))
        print("  cash 自校验: %s\n" % ("✅ 全部复现原值"
              if not mism else "⚠️ %d 处不一致 %s" % (len(mism), mism[:3])))

    if not apply:
        print("（预演模式，未写库。加 --apply 真正写入）")
        conn.close()
        return

    # ── 建备份表后写入 ──
    ts = datetime.now().strftime("%Y%m%d_%H%M")
    for tbl in ("qmt_equity", "qmt_trades", "qmt_positions", "qmt_pending"):
        bak = "%s_bak_%s" % (tbl, ts)
        c.execute("DROP TABLE IF EXISTS %s" % bak)
        c.execute("CREATE TABLE %s AS SELECT * FROM %s" % (bak, tbl))
        print("备份: %s" % bak)
    conn.commit()

    n = 0
    for sid in strategies:
        for d in days:
            v = plan[sid][d]
            c.execute("""INSERT INTO qmt_equity
                (strategy, date, cash, position_value, total_value,
                 return_pct, n_positions)
                VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(strategy, date) DO UPDATE SET
                    cash=excluded.cash,
                    position_value=excluded.position_value,
                    total_value=excluded.total_value,
                    return_pct=excluded.return_pct,
                    n_positions=excluded.n_positions""",
                (sid, d, v["cash"], v["position_value"], v["total_value"],
                 v["return_pct"], v["n_positions"]))
            n += 1

    # 清掉「非交易日」的残留行：原表按「打开页面才写」的节奏留下过周末/节假日的
    # 行，那些行 pv=0（当年那个 bug 写的），会让曲线出现假的下探。
    ph = ",".join("?" * len(days))
    c.execute("DELETE FROM qmt_equity WHERE date>=? AND date<=? "
              "AND date NOT IN (%s)" % ph, (d0, today, *days))
    removed = c.rowcount
    conn.commit()
    print("\n✅ 已写入 %d 行权益记录（%d 策略 × %d 交易日）"
          % (n, len(strategies), len(days)))
    if removed:
        print("🧹 清掉 %d 行非交易日残留（pipeline 周末/节假日假下探）" % removed)

    print("\n── 回填后各策略曲线 ──")
    c.execute("""SELECT strategy, COUNT(*) n, MIN(date) d0, MAX(date) d1,
                 MIN(position_value) pv0, MAX(position_value) pv1,
                 MIN(total_value) t0, MAX(total_value) t1
                 FROM qmt_equity GROUP BY strategy ORDER BY strategy""")
    for r in c.fetchall():
        print("  %s: %d 行 %s~%s  pv %.0f~%.0f  total %.0f~%.0f" % (
            r["strategy"], r["n"], r["d0"], r["d1"], r["pv0"], r["pv1"],
            r["t0"], r["t1"]))
    conn.close()


if __name__ == "__main__":
    main()
