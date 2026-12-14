import sqlite3
c = sqlite3.connect('data/stock_wealth.db')
cur = c.cursor()
# 用前日收盘价计算涨幅，找涨停次数最多的股票
cur.execute("""
    WITH ranked AS (
        SELECT symbol, date, close,
               LAG(close) OVER (PARTITION BY symbol ORDER BY date) AS prev_close
        FROM qfq_daily
        WHERE date >= '2024-01-01'
    )
    SELECT symbol, COUNT(*) AS n_limit
    FROM ranked
    WHERE prev_close IS NOT NULL
      AND prev_close > 0
      AND (close - prev_close) / prev_close >= 0.095
    GROUP BY symbol
    ORDER BY n_limit DESC
    LIMIT 15
""")
rows = cur.fetchall()
print("2024-至今 涨停次数 Top 15（自计算涨幅）：")
syms = []
for r in rows:
    print(f"  {r[0]}: {r[1]} 次")
    syms.append(r[0])

# 取这些股票的名称
if syms:
    ph = ','.join('?' * len(syms))
    cur.execute(f"SELECT symbol, name FROM stock_names WHERE symbol IN ({ph})", syms)
    names = {r[0]: r[1] for r in cur.fetchall()}
    print("\n标的池 JSON：")
    universe = [[s, names.get(s, '')] for s in syms[:8]]
    print(str(universe))
c.close()
