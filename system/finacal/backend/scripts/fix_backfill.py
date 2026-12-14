# -*- coding: utf-8 -*-
"""修正回补：7-31 无真实行情，清除 7-31 的错误交易和权益，
只保留 7-30 的买入。7-31 的卖出等真实数据到位后由定时任务或手动补。"""
import sqlite3
import os
import sys

# 路径按本脚本位置解析（原来硬编码迁移前的 historical 副本，会静默写错库）
_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(_BACKEND, "data", "stock_wealth.db")
sys.path.insert(0, _BACKEND)

def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()

    # 1. 删除 7-31 的所有 QMT 交易（错误的 0 pnl 卖出和重复买入）
    c.execute("DELETE FROM qmt_trades WHERE trade_date='2026-07-31'")
    print("删除 7-31 交易:", c.rowcount, "条")

    # 2. 删除 7-31 权益快照
    c.execute("DELETE FROM qmt_equity WHERE date='2026-07-31'")
    print("删除 7-31 权益:", c.rowcount, "条")

    # 3. 恢复 7-30 买入的持仓（之前被 7-31 卖出删掉了，需要重建）
    # 从 7-30 的 BUY 交易记录重建 qmt_positions
    from core import qmt_strategy
    c.execute("""SELECT strategy, symbol, name, price, qty
                 FROM qmt_trades WHERE trade_date='2026-07-30' AND action='BUY'""")
    buy_trades = [dict(r) for r in c.fetchall()]
    print("7-30 买入记录:", len(buy_trades), "条")

    # 清空持仓表重建
    c.execute("DELETE FROM qmt_positions")
    for t in buy_trades:
        c.execute("""INSERT INTO qmt_positions
            (strategy, symbol, name, qty, buy_price, buy_date, buy_order_id, predict_date)
            VALUES (?,?,?,?,?,?,?,?)""",
            (t["strategy"], t["symbol"], t["name"], t["qty"], t["price"],
             "2026-07-30", "backfill", "2026-07-29"))

    # 4. 重新刷新 7-30 权益（保持原样，已有正确数据）
    # 7-30 权益已经正确（total=999915 等），不需要改

    # 5. 生成 7-30 权益快照（如果没有的话，用正确逻辑）
    # 重新刷新一次确保正确
    class FakeQmt:
        def status(self):
            return {"ok": True, "data": {"connected": True}}
        def quotes(self, symbols):
            result = {}
            for sym in symbols:
                c.execute("SELECT close FROM qfq_daily WHERE symbol=? AND date='2026-07-30'", (sym,))
                row = c.fetchone()
                if row:
                    result[sym] = {"price": float(row["close"])}
            return {"ok": True, "data": result}

    fake = FakeQmt()
    for sid in ["s1", "s2", "s3", "s4", "s5"]:
        qmt_strategy.refresh_equity(conn, fake, sid, date_str="2026-07-30")

    conn.commit()

    # 6. 打印最终状态
    print("\n=== 最终持仓 ===")
    c.execute("SELECT strategy, symbol, name, qty, buy_price, buy_date FROM qmt_positions ORDER BY strategy, symbol")
    for r in c.fetchall():
        print("  %s %s %s qty=%s @%s" % (r["strategy"], r["symbol"], r["name"], r["qty"], r["buy_price"]))

    print("\n=== 最终权益 ===")
    c.execute("SELECT strategy, date, cash, position_value, total_value, return_pct, n_positions FROM qmt_equity ORDER BY strategy, date")
    for r in c.fetchall():
        print("  %s %s: cash=%s mv=%s total=%s ret=%s%% pos=%s" %
              (r["strategy"], r["date"], r["cash"], r["position_value"],
               r["total_value"], r["return_pct"], r["n_positions"]))

    print("\n=== 最终交易 ===")
    c.execute("SELECT strategy, trade_date, action, symbol, price, qty, pnl, pnl_pct FROM qmt_trades ORDER BY trade_date, strategy, action")
    for r in c.fetchall():
        pnl_str = " pnl=%s (%s%%)" % (r["pnl"], r["pnl_pct"]) if r["pnl"] is not None else ""
        print("  %s %s %s %s @%s qty=%s%s" %
              (r["trade_date"], r["strategy"], r["action"], r["symbol"], r["price"], r["qty"], pnl_str))

    conn.close()

if __name__ == "__main__":
    main()
