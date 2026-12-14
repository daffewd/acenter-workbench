#!/usr/bin/env python3
"""诊断 QMT 账户信息 - 在 QMT Python 3.6 环境直接运行。"""
import sys, os, json

QMT_SITE = r"D:\国金证券QMT交易端\bin.x64\Lib\site-packages"
if QMT_SITE not in sys.path:
    sys.path.insert(0, QMT_SITE)

out_path = os.path.join(os.path.dirname(__file__), '_diag_acct.txt')
sys.stdout = open(out_path, 'w', encoding='utf-8')

from xtquant import xttrader
from xtquant.xttype import StockAccount

QMT_PATH = r"D:\国金证券QMT交易端\bin.x64"
SESSION_ID = 2

print("=== 创建 trader ===")
trader = xttrader.XtQuantTrader(QMT_PATH, SESSION_ID)
trader.start()
trader.connect()
print("connected, 等待2秒...")
import time
time.sleep(2)

print("\n=== query_account_status ===")
try:
    statuses = trader.query_account_status()
    print(f"返回类型: {type(statuses)}, 数量: {len(statuses) if statuses else 0}")
    if statuses:
        for i, s in enumerate(statuses):
            print(f"  [{i}] account_id={getattr(s,'account_id','?')} status={getattr(s,'status','?')} type={getattr(s,'account_type','?')}")
    else:
        print("  空，可能QMT客户端未登录交易端")
except Exception as e:
    print(f"  异常: {e}")

print("\n=== query_account_infos ===")
try:
    infos = trader.query_account_infos()
    print(f"返回类型: {type(infos)}, 数量: {len(infos) if infos else 0}")
    if infos:
        for i, info in enumerate(infos):
            print(f"  [{i}] account_id={getattr(info,'account_id','?')} type={getattr(info,'account_type','?')}")
            print(f"       dir: {[a for a in dir(info) if not a.startswith('_')][:20]}")
except Exception as e:
    print(f"  异常: {e}")

print("\n=== 尝试用空account查询 ===")
try:
    acc = StockAccount("")
    asset = trader.query_stock_asset(acc)
    print(f"asset: {asset}")
except Exception as e:
    print(f"  异常: {e}")

trader.stop()
print("\n=== 完成 ===")
