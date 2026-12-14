# -*- coding: utf-8 -*-
"""检测 QMT 自带 Python 环境能否加载 xtquant。

由 finacal 主进程通过 subprocess 调用，输出 JSON 结果到 stdout。
"""
import sys
import os
import json

# 把 QMT 的 site-packages 加入搜索路径
QMT_SITE = r"D:\国金证券QMT交易端\bin.x64\Lib\site-packages"
if QMT_SITE not in sys.path:
    sys.path.insert(0, QMT_SITE)

result = {
    "python": sys.version.split()[0],
    "executable": sys.executable,
    "xtquant_loaded": False,
    "xtdata_ok": False,
    "xttrader_ok": False,
    "error": None,
}

try:
    from xtquant import xtdata
    result["xtdata_ok"] = True
    result["xtquant_loaded"] = True
except Exception as e:
    result["error"] = f"xtdata: {type(e).__name__}: {e}"

try:
    from xtquant import xttrader
    result["xttrader_ok"] = True
except Exception as e:
    prev = result.get("error") or ""
    result["error"] = (prev + " | " if prev else "") + f"xttrader: {type(e).__name__}: {e}"

out_path = os.path.join(os.path.dirname(__file__), "qmt_env_result.json")
with open(out_path, "w", encoding="utf-8") as f:
    f.write(json.dumps(result, ensure_ascii=False, indent=2))
print(json.dumps(result, ensure_ascii=False))
