# -*- coding: utf-8 -*-
"""调试 QMT get_full_tick 原始字段值，看价格单位。"""
import sys
import os
import json

QMT_SITE = r"D:\国金证券QMT交易端\bin.x64\Lib\site-packages"
if QMT_SITE not in sys.path:
    sys.path.insert(0, QMT_SITE)

from xtquant import xtdata

symbols = ["600519.SH", "000001.SZ"]
xtdata.subscribe_quote(symbols)
data = xtdata.get_full_tick(symbols)

out = {}
for qs, raw in data.items():
    if isinstance(raw, dict) and "fields" in raw and "value" in raw:
        fields = raw["fields"]
        values = raw["value"]
        row = dict(zip(fields, values[0])) if values else {}
    else:
        row = raw if isinstance(raw, dict) else {}
    out[qs] = {
        "raw_keys": list(row.keys()) if isinstance(row, dict) else "not_dict",
        "lastPrice": row.get("lastPrice"),
        "lastClose": row.get("lastClose"),
        "open": row.get("open"),
        "high": row.get("high"),
        "low": row.get("low"),
        "volume": row.get("volume"),
        "amount": row.get("amount"),
        "stockName": row.get("stockName"),
    }

out_path = os.path.join(os.path.dirname(__file__), "qmt_raw_debug.json")
with open(out_path, "w", encoding="utf-8") as f:
    f.write(json.dumps(out, ensure_ascii=False, indent=2, default=str))
print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
