# -*- coding: utf-8 -*-
"""调试 QMT kline 接口 - 带错误捕获。"""
import sys
import os
import json
import time
import traceback

QMT_SITE = r"D:\国金证券QMT交易端\bin.x64\Lib\site-packages"
if QMT_SITE not in sys.path:
    sys.path.insert(0, QMT_SITE)

result = {"steps": []}

try:
    from xtquant import xtdata
    result["steps"].append("import xtdata ok")

    qs = "600519.SH"
    result["steps"].append("download_history_data start")
    ret = xtdata.download_history_data(qs, "1d")
    result["download_ret"] = ret
    result["steps"].append(f"download ret={ret}")

    time.sleep(2)
    result["steps"].append("slept 2s")

    # 方式1：用 start_time/end_time 字符串日期
    k = xtdata.get_market_data_ex(
        [],
        [qs],
        period="1d",
        start_time="20250601",
        end_time="20250715",
        count=-1,
        dividend_type="front",
    )
    result["k_type"] = str(type(k))
    result["k_keys"] = list(k.keys()) if k else None
    if k and qs in k:
        df = k[qs]
        result["df_type"] = str(type(df))
        if hasattr(df, '__len__'):
            result["df_len"] = len(df)
        if hasattr(df, 'columns'):
            result["df_columns"] = list(df.columns)
        # 看 index 类型和前几个值
        if hasattr(df, 'index'):
            result["index_type"] = str(type(df.index))
            result["index_sample"] = [str(x) for x in list(df.index)[:5]]
            # 看 index.name
            result["index_name"] = str(df.index.name)
        if hasattr(df, 'iloc') and len(df) > 0:
            row0 = df.iloc[0]
            result["row0"] = {c: str(row0[c]) for c in df.columns}
except Exception as e:
    result["error"] = traceback.format_exc()

out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_kline_debug.json")
with open(out_path, "w", encoding="utf-8") as f:
    f.write(json.dumps(result, ensure_ascii=False, indent=2, default=str))
