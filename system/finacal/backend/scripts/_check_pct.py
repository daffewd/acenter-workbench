import sqlite3
c = sqlite3.connect('data/stock_wealth.db')
cur = c.cursor()
# 检查 pct_chg 字段
cur.execute("SELECT pct_chg FROM qfq_daily WHERE symbol='600519' AND date>='2024-01-01' ORDER BY date DESC LIMIT 10")
print("茅台 pct_chg 样本:", [r[0] for r in cur.fetchall()])
# 统计 pct_chg 分布
cur.execute("""
    SELECT MIN(pct_chg), MAX(pct_chg), AVG(pct_chg),
           SUM(CASE WHEN pct_chg >= 9.5 THEN 1 ELSE 0 END),
           SUM(CASE WHEN pct_chg >= 5 THEN 1 ELSE 0 END),
           COUNT(*)
    FROM qfq_daily WHERE date >= '2024-01-01'
""")
r = cur.fetchone()
print(f"pct_chg 范围: {r[0]} ~ {r[1]}, 平均: {r[2]:.4f}")
print(f">=9.5%: {r[3]} 条, >=5%: {r[4]} 条, 总: {r[5]} 条")
# 看最大涨幅的几条
cur.execute("SELECT symbol, date, close, pct_chg FROM qfq_daily WHERE date>='2024-01-01' ORDER BY pct_chg DESC LIMIT 5")
print("\n涨幅 Top 5:")
for r in cur.fetchall():
    print(f"  {r[0]} {r[1]} close={r[2]} pct_chg={r[3]}")
c.close()
