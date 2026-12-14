# -*- coding: utf-8 -*-
"""补交易日数据：检查 qfq 数据 + 生成预测 + 模拟买卖回补。"""
import sqlite3
import sys
import os
from datetime import datetime

DB = r"<PERSONAL_ROOT>\finacal\data\stock_wealth.db"

def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()

    # 1. qfq_daily 最新数据
    c.execute("SELECT MAX(date) AS mx FROM qfq_daily")
    qfq_latest = c.fetchone()["mx"]
    print("qfq_daily 最新日期:", qfq_latest)
    c.execute("SELECT DISTINCT date FROM qfq_daily WHERE date >= '2026-07-28' ORDER BY date")
    print("最近日期列表:", [r["date"] for r in c.fetchall()])

    # 2. 现有预测日期
    c.execute("SELECT DISTINCT predict_date FROM limit_up_predictions ORDER BY predict_date DESC LIMIT 5")
    pred_dates = [r["predict_date"] for r in c.fetchall()]
    print("已有预测日期:", pred_dates)

    # 3. qmt_trades 现有交易
    c.execute("SELECT strategy, trade_date, action, COUNT(*) AS n FROM qmt_trades GROUP BY strategy, trade_date, action ORDER BY trade_date DESC, strategy LIMIT 20")
    trades = [dict(r) for r in c.fetchall()]
    print("QMT 交易记录:", trades if trades else "无")

    # 4. qmt_equity 现有权益
    c.execute("SELECT strategy, date, total_value, return_pct FROM qmt_equity ORDER BY date DESC, strategy LIMIT 20")
    equity = [dict(r) for r in c.fetchall()]
    print("QMT 权益记录:", equity if equity else "无")

    conn.close()

if __name__ == "__main__":
    main()
