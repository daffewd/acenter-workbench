# -*- coding: utf-8 -*-
"""手动触发 QMT 策略的 paper 模式每日闭环（等价于每天收盘后定时任务跑的那次）。

用法：
  python scripts/run_qmt_paper.py                 # 跑设置里所有策略（今天）
  python scripts/run_qmt_paper.py s1              # 只跑 s1
  python scripts/run_qmt_paper.py s1 --date 2026-09-22
  python scripts/run_qmt_paper.py --force         # 忽略「当日已跑过」标记重跑

任务本身幂等（qmt_paper_runs 标记 + 逻辑本身幂等），重复跑不会重复成交。
"""
import os
import sqlite3
import sys
import json

_HERE = os.path.dirname(os.path.abspath(__file__))
_BACKEND = os.path.dirname(_HERE)
sys.path.insert(0, _BACKEND)

from core import qmt_strategy as qs  # noqa: E402

DB = os.path.join(_BACKEND, "data", "stock_wealth.db")


def main():
    args = [a for a in sys.argv[1:]]
    force = "--force" in args
    date_str = None
    if "--date" in args:
        i = args.index("--date")
        date_str = args[i + 1]
        args = args[:i] + args[i + 2:]
    wanted = [a for a in args if not a.startswith("--")]

    st = qs.load_settings()
    strategies = wanted or st["strategies"]
    print("模式: %s | 策略: %s | 单只预算: %.1f%% | Top-K: %d"
          % (st["mode"], strategies, st.get("position_pct") or 0, st["top_k"]))
    if st["mode"] != "paper":
        print("⚠️ 当前模式是 live，本脚本只跑 paper 闭环。"
              "要跑请先把 data/qmt_strategy_settings.json 的 mode 改成 paper。")

    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    total = {"filled": 0, "sold": 0, "placed": 0}
    try:
        for sid in strategies:
            r = qs.run_paper_daily(conn, sid, date_str=date_str, force=force)
            if r.get("skipped"):
                print("\n[%s] 跳过：%s" % (sid, r.get("reason")))
                continue
            print("\n[%s] %s" % (sid, r["date"]))
            print("  成交买入 %d 笔：" % len(r["filled"]))
            for f in r["filled"]:
                print("    %s %s %s股 @%.2f" % (f["symbol"], f["name"],
                                                f["qty"], f["price"]))
            print("  卖出 %d 笔：" % len(r["sold"]))
            for s in r["sold"]:
                print("    %s %s %s股 @%.2f  pnl=%s (%s%%)"
                      % (s["symbol"], s["name"], s["qty"], s["price"],
                         s["pnl"], s["pnl_pct"]))
            print("  新挂单 %d 笔：" % len(r["placed"]))
            for p in r["placed"]:
                print("    #%s %s %s 参考 %s股 @%.2f"
                      % (p.get("rank"), p["symbol"], p["name"],
                         p.get("ref_qty"), p.get("ref_price") or 0))
            if r.get("waiting"):
                print("  顺延等待: %s" % r["waiting"])
            if r.get("cancelled"):
                print("  撤单: %s" % r["cancelled"])
            print("  ── 现金 %.2f + 市值 %.2f = %.2f  收益率 %.3f%%  持仓 %d"
                  % (r["cash"], r["position_value"], r["total_value"],
                     r["return_pct"], r["n_positions"]))
            total["filled"] += len(r["filled"])
            total["sold"] += len(r["sold"])
            total["placed"] += len(r["placed"])
            conn.commit()
    finally:
        conn.close()
    print("\n合计：买入成交 %d / 卖出 %d / 新挂单 %d"
          % (total["filled"], total["sold"], total["placed"]))


if __name__ == "__main__":
    main()
