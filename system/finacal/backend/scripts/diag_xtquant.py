#!/usr/bin/env python3
"""诊断 xtquant API - 查找 StockAccount 和 XtQuantTrader 方法。"""
import sys, os

QMT_SITE = r"D:\国金证券QMT交易端\bin.x64\Lib\site-packages"
if QMT_SITE not in sys.path:
    sys.path.insert(0, QMT_SITE)

out_path = os.path.join(os.path.dirname(__file__), '_diag_out.txt')
sys.stdout = open(out_path, 'w', encoding='utf-8')

from xtquant import xttrader
from xtquant import xttype
from xtquant import xtconstant

# StockAccount 可能在 xttype 里
print("=" * 60)
print("[xttype] 可用属性:")
for a in dir(xttype):
    if not a.startswith('_'):
        print(f"  {a}")

print("\n[xtconstant] 关键常量:")
for a in dir(xtconstant):
    if not a.startswith('_'):
        v = getattr(xtconstant, a)
        if isinstance(v, (int, str)):
            print(f"  {a} = {v}")

# XtQuantTrader 方法
print("\n" + "=" * 60)
print("[XtQuantTrader] 方法:")
trader_attrs = [a for a in dir(xttrader.XtQuantTrader) if not a.startswith('_')]
for a in trader_attrs:
    print(f"  {a}")

# StockAccount 查找
print("\n" + "=" * 60)
print("StockAccount 查找:")
for mod_name in ['xttrader', 'xttype', 'xtconstant']:
    mod = sys.modules.get('xtquant.' + mod_name)
    if mod and hasattr(mod, 'StockAccount'):
        print(f"  Found in xtquant.{mod_name}")
        break
else:
    print("  Not found in xttrader/xttype/xtconstant")
    # 尝试 import
    try:
        from xtquant.xttype import StockAccount
        print(f"  from xtquant.xttype import StockAccount: OK")
    except Exception as e:
        print(f"  from xtquant.xttype import StockAccount: FAIL - {e}")

# 检查 xttrader.py 源码里的类定义
print("\n" + "=" * 60)
print("[xttrader.py] 源码中的 class 定义:")
try:
    src = open(xttrader.__file__, encoding='utf-8').read()
    import re
    classes = re.findall(r'^class\s+(\w+)', src, re.MULTILINE)
    print(f"  classes: {classes}")
    # 找 order_stock 相关方法
    methods = re.findall(r'def\s+(order_\w+|place_\w+|cancel_\w+|query_\w+|subscribe_\w+|connect\w*)', src)
    print(f"  trade methods: {methods}")
except Exception as e:
    print(f"  读取源码失败: {e}")
