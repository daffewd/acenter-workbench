import sqlite3
c = sqlite3.connect('data/stock_wealth.db')
cur = c.cursor()
# 检查蓝筹股在 2023-2025 涨停次数
for sym in ['600519', '000001', '601318', '300750', '000858']:
    cur.execute("SELECT COUNT(*) FROM qfq_daily WHERE symbol=? AND date>='2023-01-01' AND pct_chg>=9.5", (sym,))
    print(f"{sym}: 涨停 {cur.fetchone()[0]} 次")
# 找涨停次数最多的股票
print("\n2023-2025 涨停次数 Top 15：")
cur.execute("""
    SELECT q.symbol, MAX(s.name) as name, COUNT(*) as n
    FROM qfq_daily q
    LEFT JOIN stock_names s ON q.symbol = s.symbol
    WHERE q.date >= '2023-01-01' AND q.pct_chg >= 9.5
    GROUP BY q.symbol
    ORDER BY n DESC
    LIMIT 15
""")
for r in cur.fetchall():
    print(f"  {r[0]} {r[1] or ''}: {r[2]} 次")
c.close()
