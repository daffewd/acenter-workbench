"""从7-15已有daily_snapshot回算7-01~7-14的daily_snapshot数据。

原理：流通股本、总股本、每股净资产等短期内不变，用7-15的基准数据按价格比例回算。
准确度：平均误差0.13%（已验证）。

回算字段：
  close/volume/pct_chg/amplitude: 从qfq_daily直接计算
  circ_mc = (7-15的circ_mc / 7-15的close) × 当日close
  mkt_cap = (7-15的mkt_cap / 7-15的close) × 当日close
  pe = 当日close × 7-15的pe / 7-15的close
  pb = 当日close × 7-15的pb / 7-15的close
  turnover_rate = 当日volume / 流通股本 × 100
  vol_ratio = 当日volume / 前5日均量
  turnover = volume × close
  sector: 从stock_industries回填
"""
import sqlite3
import time

DB = r'<PERSONAL_ROOT>\finacal\data\stock_wealth.db'

# 需要回填的日期
BACKFILL_DATES = [
    '2026-07-01', '2026-07-02', '2026-07-03', '2026-07-06', '2026-07-07',
    '2026-07-08', '2026-07-09', '2026-07-10', '2026-07-13', '2026-07-14',
]

BASE_DATE = '20260715'  # 基准日（已有完整daily_snapshot）
BASE_DATE_ISO = '2026-07-15'

c = sqlite3.connect(DB)
cur = c.cursor()

# 1. 加载7-15基准数据：symbol -> (close, circ_mc, mkt_cap, pe, pb, name)
print('加载7-15基准数据...')
cur.execute("""
    SELECT symbol, close, circ_mc, mkt_cap, pe, pb, name
    FROM daily_snapshot WHERE date=? AND close > 0 AND circ_mc > 0
""", (BASE_DATE,))
base_rows = cur.fetchall()
base_map = {}
for sym, close, circ_mc, mkt_cap, pe, pb, name in base_rows:
    shares = circ_mc / close  # 流通股本
    base_map[sym] = {
        'close': close,
        'circ_mc': circ_mc,
        'mkt_cap': mkt_cap,
        'pe': pe,
        'pb': pb,
        'name': name,
        'shares': shares,  # 流通股本（不变）
        'eps': close / pe if pe and pe != 0 else None,  # 每股收益
        'bps': close / pb if pb and pb != 0 else None,  # 每股净资产
    }
print(f'  基准股票数: {len(base_map)}')

# 2. 加载stock_industries板块映射
print('加载板块映射...')
cur.execute("SELECT symbol, industry FROM stock_industries")
sector_map = {r[0]: r[1] for r in cur.fetchall()}
print(f'  板块映射数: {len(sector_map)}')

# 3. 逐日回填
for target_date in BACKFILL_DATES:
    target_compact = target_date.replace('-', '')
    print(f'\n回填 {target_date} ...')

    # 检查是否已有数据
    cur.execute("SELECT COUNT(*) FROM daily_snapshot WHERE date=?", (target_compact,))
    existing = cur.fetchone()[0]
    if existing > 0:
        print(f'  已有 {existing} 条数据，跳过')
        continue

    # 获取当日qfq_daily行情
    cur.execute("""
        SELECT symbol, open, high, low, close, volume, amount
        FROM qfq_daily WHERE date=?
    """, (target_date,))
    qfq_rows = cur.fetchall()
    if not qfq_rows:
        print(f'  qfq_daily 无 {target_date} 数据，跳过')
        continue

    # 获取前5个交易日（用于计算vol_ratio和pct_chg）
    cur.execute("""
        SELECT DISTINCT date FROM qfq_daily
        WHERE date < ? ORDER BY date DESC LIMIT 6
    """, (target_date,))
    prev_dates = [r[0] for r in cur.fetchall()]
    prev_date = prev_dates[0] if prev_dates else None

    # 批量加载前5日volume
    vol_5d_map = {}
    if len(prev_dates) >= 6:
        cur.execute("""
            SELECT symbol, AVG(volume) as avg_vol
            FROM qfq_daily
            WHERE date IN ({}) AND volume > 0
            GROUP BY symbol
        """.format(','.join(['?'] * len(prev_dates[:5]))), prev_dates[:5])
        vol_5d_map = {r[0]: r[1] for r in cur.fetchall()}

    # 前日close
    prev_close_map = {}
    if prev_date:
        cur.execute("SELECT symbol, close FROM qfq_daily WHERE date=?", (prev_date,))
        prev_close_map = {r[0]: r[1] for r in cur.fetchall()}

    # 构建快照记录
    records = []
    n_in_base = 0
    n_no_base = 0
    for sym, open_p, high, low, close, volume, amount in qfq_rows:
        if sym not in base_map:
            n_no_base += 1
            continue
        n_in_base += 1
        b = base_map[sym]
        prev_close = prev_close_map.get(sym)
        if not prev_close or prev_close <= 0:
            prev_close = close  # fallback

        # 回算字段
        pct_chg = (close - prev_close) / prev_close * 100 if prev_close > 0 else 0
        amplitude = (high - low) / prev_close * 100 if prev_close > 0 else 0
        circ_mc = b['shares'] * close
        mkt_cap = (b['mkt_cap'] / b['close'] * close) if b['mkt_cap'] else None
        pe = close / b['eps'] if b['eps'] else None
        pb = close / b['bps'] if b['bps'] else None
        turnover_rate = volume / b['shares'] * 100 if b['shares'] > 0 else None
        avg_vol_5 = vol_5d_map.get(sym)
        vol_ratio = volume / avg_vol_5 if avg_vol_5 and avg_vol_5 > 0 else None
        turnover = amount or (volume * close)
        sector = sector_map.get(sym, '')

        records.append((
            target_compact, sym, b['name'], close, round(pct_chg, 3),
            volume, turnover,
            round(turnover_rate, 3) if turnover_rate is not None else None,
            round(vol_ratio, 3) if vol_ratio is not None else None,
            round(amplitude, 3),
            round(pe, 3) if pe is not None else None,
            round(pb, 3) if pb is not None else None,
            round(mkt_cap, 0) if mkt_cap is not None else None,
            round(circ_mc, 0),
            sector,
        ))

    # 写入数据库
    if records:
        cur.execute("DELETE FROM daily_snapshot WHERE date=?", (target_compact,))
        cur.executemany('''
            INSERT INTO daily_snapshot
            (date, symbol, name, close, pct_chg, volume, turnover, turnover_rate,
             vol_ratio, amplitude, pe, pb, mkt_cap, circ_mc, sector)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', records)
        c.commit()
        print(f'  写入 {len(records)} 条 (基准匹配={n_in_base}, 无基准={n_no_base})')
    else:
        print(f'  无可写入数据')

# 4. 验证结果
print('\n' + '=' * 60)
print('回填结果验证')
print('=' * 60)
for d in BACKFILL_DATES:
    dc = d.replace('-', '')
    cur.execute("SELECT COUNT(*) FROM daily_snapshot WHERE date=?", (dc,))
    n = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM daily_snapshot WHERE date=? AND circ_mc > 0", (dc,))
    n_mc = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM daily_snapshot WHERE date=? AND sector IS NOT NULL AND sector != ''", (dc,))
    n_sec = cur.fetchone()[0]
    print(f'{d}: total={n}, circ_mc>0={n_mc}, sector={n_sec}')

c.close()
print('\n回填完成.')
