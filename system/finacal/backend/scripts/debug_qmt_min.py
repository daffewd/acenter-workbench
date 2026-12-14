# -*- coding: utf-8 -*-
"""调试 QMT 分时数据。"""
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
    result["steps"].append("import ok")

    qs = "600519.SH"
    # 下载分时数据
    for period in ["1m", "5m", "15m"]:
        try:
            ret = xtdata.download_history_data(qs, period)
            result["steps"].append(f"download {period} ret={ret}")
        except Exception as e:
            result["steps"].append(f"download {period} err: {e}")

    time.sleep(1)

    # 昨日分时（现在凌晨，今日数据可能未就绪）
    yesterday = time.strftime("%Y%m%d", time.localtime(time.time() - 86400))
    for period in ["1m", "5m"]:
        k = xtdata.get_market_data_ex(
            [],
            [qs],
            period=period,
            start_time=yesterday,
            end_time=yesterday,
            count=-1,
        )
        result[f"{period}_type"] = str(type(k))
        result[f"{period}_keys"] = list(k.keys()) if k else None
        if k and qs in k:
            df = k[qs]
            result[f"{period}_len"] = len(df)
            if hasattr(df, 'index'):
                result[f"{period}_idx_type"] = str(type(df.index))
                result[f"{period}_idx_sample"] = [str(x) for x in list(df.index)[:3]]
                result[f"{period}_idx_last"] = [str(x) for x in list(df.index)[-3:]]
            if hasattr(df, 'columns'):
                result[f"{period}_cols"] = list(df.columns)
            if len(df) > 0:
                row0 = df.iloc[0]
                result[f"{period}_row0"] = {c: str(row0[c]) for c in df.columns}
except Exception as e:
    result["error"] = traceback.format_exc()

out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_min_debug.json")
with open(out, "w", encoding="utf-8") as f:
    f.write(json.dumps(result, ensure_ascii=False, indent=2, default=str))
