# -*- coding: utf-8 -*-
"""回补 QMT 策略交易日数据：
  1. 等 qfq 刷新完成
  2. 生成 7-30、7-31 的涨停预测（s1-s5）
  3. 回补 QMT 策略交易：
     - 7-30 买入（用 7-29 预测的 Top-5）
     - 7-31 卖出（用 7-30 收盘价）
     - 7-31 买入（用 7-30 预测的 Top-5）—— 模拟 T+1 实盘时序
  4. 刷新权益快照

注意：这是基于历史数据的回放模拟，不调用 QMT 真实下单。

⚠️ 历史脚本，勿直接跑：它只回补 2026-07-30/31 这两天，且当年的 100 股仓位在
100 万账户上只有 0.2%，权益曲线看不出策略好坏。要「每天自动模拟」请用
core/qmt_strategy.run_paper_daily（paper 模式，17:05 + 日K拉完后链式触发）；
要修历史曲线请用 scripts/fix_qmt_equity.py。
"""
import sqlite3
import time
import os
import sys
from datetime import datetime

# 路径按本脚本位置解析：原来硬编码 <PERSONAL_ROOT>\finacal（迁移前的
# 历史副本，早已不是运行中的后端），一旦有人跑这个脚本就会静默写到另一个库。
_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(_BACKEND, "data", "stock_wealth.db")
sys.path.insert(0, _BACKEND)

LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backfill_qmt.log")

def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def wait_qfq_done(timeout=3600):
    """等 qfq 刷新完成。通过 API 查状态。"""
    import urllib.request
    import json
    start = time.time()
    while time.time() - start < timeout:
        try:
            req = urllib.request.Request("http://127.0.0.1:57777/api/qfq/status")
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if not data.get("running"):
                log("qfq 刷新完成: done=%s, ok=%s, failed=%s" %
                    (data.get("done"), data.get("ok"), data.get("failed")))
                return True
            log("等待 qfq: done=%s/%s" % (data.get("done"), data.get("total")))
        except Exception as e:
            log("查 qfq 状态失败: %s" % e)
        time.sleep(30)
    log("等 qfq 超时")
    return False

def generate_predictions(predict_date):
    """生成指定日期的 s1-s5 预测。"""
    from core import limit_up_predictor as predictor
    conn = sqlite3.connect(DB)
    try:
        predictor.ensure_tables(conn)
        for s in predictor.STRATEGIES:
            sid = s["id"]
            # 已存在则跳过
            c = conn.cursor()
            c.execute("SELECT COUNT(*) FROM limit_up_predictions WHERE predict_date=? AND strategy=?",
                      (predict_date, sid))
            if c.fetchone()[0] > 0:
                log("  %s 预测已存在, 跳过" % sid)
                continue
            try:
                predictor.generate_prediction(conn, predict_date, top_k=50, save=True, strategy=sid)
                log("  %s 预测生成成功" % sid)
            except Exception as e:
                log("  %s 预测生成失败: %s" % (sid, e))
        conn.commit()
    finally:
        conn.close()

def backfill_strategy_trades():
    """回补 QMT 策略交易记录（回放模式，不调 QMT 真实下单）。

    时序：
      7-30: 买入（用 7-29 预测 Top-5，按 7-30 开盘价/收盘价成交）
      7-31: 卖出（按 7-31 收盘价），买入（用 7-30 预测 Top-5）
    """
    from core import limit_up_predictor as predictor
    from core import qmt_strategy

    class FakeQmt:
        """回放模式 fake qmt_client：不真实下单，只返回成功。"""
        def status(self):
            return {"ok": True, "data": {"connected": True}}
        def quotes(self, symbols):
            # 用 qfq_daily 最新收盘价作为行情
            conn = sqlite3.connect(DB)
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            result = {}
            for sym in symbols:
                c.execute("""SELECT close FROM qfq_daily
                             WHERE symbol=? ORDER BY date DESC LIMIT 1""", (sym,))
                row = c.fetchone()
                if row:
                    result[sym] = {"price": float(row["close"])}
            conn.close()
            return {"ok": True, "data": result}

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    fake_qmt = FakeQmt()

    try:
        # 清空旧数据（重新回补）
        c = conn.cursor()
        for sid in ["s1", "s2", "s3", "s4", "s5"]:
            c.execute("DELETE FROM qmt_positions WHERE strategy=?", (sid,))
            c.execute("DELETE FROM qmt_trades WHERE strategy=?", (sid,))
            c.execute("DELETE FROM qmt_equity WHERE strategy=?", (sid,))
        conn.commit()

        # === 7-30: 用 7-29 预测买入 ===
        log("=== 7-30: 用 7-29 预测买入 ===")
        buy_date_1 = "2026-07-30"
        predict_date_1 = "2026-07-29"
        for sid in ["s1", "s2", "s3", "s4", "s5"]:
            data = predictor.get_today_predictions(conn, predict_date=predict_date_1, strategy=sid)
            if not data or not data.get("predictions"):
                log("  %s 无 %s 预测" % (sid, predict_date_1))
                continue
            preds = data["predictions"][:5]
            # 改 trade_date 为 7-30
            # 直接调 run_strategy_buy 但需要重写 trade_date
            # 用内部函数直接插入
            for p in preds:
                sym = str(p.get("symbol", "")).strip()
                name = p.get("name", "")
                close = float(p.get("close", 0) or 0)
                if not sym or close <= 0:
                    continue
                # 用 7-30 实际开盘价作为买入价（从 qfq_daily 取）
                c.execute("SELECT open, close FROM qfq_daily WHERE symbol=? AND date=?", (sym, buy_date_1))
                row = c.fetchone()
                buy_price = float(row["open"]) if row else close
                qty = 100
                qmt_strategy._insert_trade(
                    conn, sid, "BUY", sym, name,
                    price=buy_price, qty=qty,
                    order_id="backfill_%s_%s" % (sid, sym),
                    status="filled", traded_qty=qty,
                    note="rank=%s backfill buy" % p.get("rank", 0),
                    trade_date=buy_date_1)
                qmt_strategy._upsert_position(
                    conn, sid, sym, name, qty, buy_price,
                    buy_date_1, "backfill", predict_date_1)
                log("  %s BUY %s @%s qty=%s" % (sid, sym, buy_price, qty))

        # === 7-30 权益快照 ===
        for sid in ["s1", "s2", "s3", "s4", "s5"]:
            qmt_strategy.refresh_equity(conn, fake_qmt, sid, date_str=buy_date_1)

        # === 7-31: 卖出 7-30 买入的持仓 ===
        log("=== 7-31: 卖出 7-30 持仓 ===")
        sell_date = "2026-07-31"
        for sid in ["s1", "s2", "s3", "s4", "s5"]:
            positions = qmt_strategy._get_positions(conn, sid)
            for pos in positions:
                sym = pos["symbol"]
                buy_price = float(pos["buy_price"])
                qty = int(pos["qty"])
                # 用 7-31 收盘价卖出
                c.execute("SELECT close FROM qfq_daily WHERE symbol=? AND date=?", (sym, sell_date))
                row = c.fetchone()
                sell_price = float(row["close"]) if row else buy_price
                pnl = (sell_price - buy_price) * qty
                pnl_pct = (sell_price / buy_price - 1.0) * 100 if buy_price > 0 else 0
                qmt_strategy._insert_trade(
                    conn, sid, "SELL", sym, pos.get("name", ""),
                    price=sell_price, qty=qty,
                    order_id="backfill_sell_%s_%s" % (sid, sym),
                    status="filled", traded_qty=qty,
                    pnl=round(pnl, 2), pnl_pct=round(pnl_pct, 3),
                    note="backfill sell buy@%s on %s" % (buy_price, buy_date_1),
                    trade_date=sell_date)
                qmt_strategy._delete_position(conn, sid, sym)
                log("  %s SELL %s @%s pnl=%s (%.2f%%)" % (sid, sym, sell_price, round(pnl, 2), pnl_pct))
            # 7-31 卖出后权益快照
            qmt_strategy.refresh_equity(conn, fake_qmt, sid, date_str=sell_date)

        # === 7-31: 用 7-30 预测买入（模拟当日 09:35 买入） ===
        log("=== 7-31: 用 7-30 预测买入 ===")
        predict_date_2 = "2026-07-30"
        for sid in ["s1", "s2", "s3", "s4", "s5"]:
            data = predictor.get_today_predictions(conn, predict_date=predict_date_2, strategy=sid)
            if not data or not data.get("predictions"):
                log("  %s 无 %s 预测" % (sid, predict_date_2))
                continue
            preds = data["predictions"][:5]
            for p in preds:
                sym = str(p.get("symbol", "")).strip()
                name = p.get("name", "")
                close = float(p.get("close", 0) or 0)
                if not sym or close <= 0:
                    continue
                # 用 7-31 开盘价买入
                c.execute("SELECT open, close FROM qfq_daily WHERE symbol=? AND date=?", (sym, sell_date))
                row = c.fetchone()
                buy_price = float(row["open"]) if row else close
                qty = 100
                qmt_strategy._insert_trade(
                    conn, sid, "BUY", sym, name,
                    price=buy_price, qty=qty,
                    order_id="backfill2_%s_%s" % (sid, sym),
                    status="filled", traded_qty=qty,
                    note="rank=%s backfill buy" % p.get("rank", 0),
                    trade_date=sell_date)
                qmt_strategy._upsert_position(
                    conn, sid, sym, name, qty, buy_price,
                    sell_date, "backfill", predict_date_2)
                log("  %s BUY %s @%s qty=%s" % (sid, sym, buy_price, qty))

        # === 最终权益快照（7-31） ===
        for sid in ["s1", "s2", "s3", "s4", "s5"]:
            qmt_strategy.refresh_equity(conn, fake_qmt, sid, date_str=sell_date)

        conn.commit()
        log("=== 回补完成 ===")

        # 打印汇总
        for sid in ["s1", "s2", "s3", "s4", "s5"]:
            c.execute("""SELECT date, total_value, return_pct, n_positions
                         FROM qmt_equity WHERE strategy=? ORDER BY date""", (sid,))
            for r in c.fetchall():
                log("  %s %s: total=%s ret=%s%% pos=%s" %
                    (sid, r["date"], r["total_value"], r["return_pct"], r["n_positions"]))
    finally:
        conn.close()

def main():
    open(LOG_FILE, "w").close()
    log("开始回补 QMT 策略交易日数据")

    # 1. 等 qfq 刷新完成
    if not wait_qfq_done():
        log("qfq 未完成，退出")
        return

    # 2. 生成 7-30、7-31 预测
    log("=== 生成 7-30 预测 ===")
    generate_predictions("2026-07-30")
    # 7-31 预测需要 7-31 的 qfq 数据，可能还没有
    log("=== 生成 7-31 预测 ===")
    generate_predictions("2026-07-31")

    # 3. 回补 QMT 策略交易
    backfill_strategy_trades()

    log("全部完成")

if __name__ == "__main__":
    main()
