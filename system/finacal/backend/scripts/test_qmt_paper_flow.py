# -*- coding: utf-8 -*-
"""回归测试：paper 模式每日闭环的跨日现金流与 T+1 时序。

为什么需要它：paper 闭环的「先卖后买」顺序不是随便定的。最早的实现是
「开盘买 → 收盘卖」，从第 2 个交易日起必然撞死结——当日开盘要花掉 ~90% 资金
买入，而回款要等当日收盘卖掉昨日持仓才拿得到，账面现金根本不够（第一版实现在
这里会一直买入失败）。这个测试用一串人造日K把 3 个交易日的链路跑一遍，
断言：挂单 → 次日开盘成交 → 再次日开盘卖出并配对 pnl，且现金全程够用。

在临时目录建一个最小 schema 的库跑，绝不碰真实 stock_wealth.db。
用法：python scripts/test_qmt_paper_flow.py
"""
import os
import shutil
import sqlite3
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_BACKEND = os.path.dirname(_HERE)
sys.path.insert(0, _BACKEND)

from core import qmt_strategy as qs  # noqa: E402

INIT = 1000000.0
DAYS = ["2026-03-02", "2026-03-03", "2026-03-04", "2026-03-05"]   # 周一到周四
# 每人造日K：open / close
BARS = {
    "AAA": {"2026-03-02": (10.00, 10.50), "2026-03-03": (11.00, 11.60),
            "2026-03-04": (12.00, 11.80), "2026-03-05": (12.50, 13.20)},
}
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print("%s %s%s" % ("PASS" if ok else "FAIL", name,
                       ("  | " + str(detail)[:200]) if detail != "" else ""))


def make_db(symbols):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("""CREATE TABLE qfq_daily (
        symbol TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL,
        volume REAL, amount REAL, pct_chg REAL, adj_factor REAL,
        source TEXT, updated_at TEXT, PRIMARY KEY (symbol, date))""")
    c.execute("""CREATE TABLE limit_up_predictions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, predict_date TEXT, strategy TEXT,
        target_date TEXT, symbol TEXT, name TEXT, score REAL, rank INTEGER,
        features_json TEXT, actual_limit_up INTEGER, actual_pct REAL,
        verified_at TEXT, actual_d1_touch INTEGER, high_confidence INTEGER,
        hc_prob REAL)""")
    for sym, bars in BARS.items():
        for d, (o, cl) in bars.items():
            c.execute("INSERT INTO qfq_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (sym, d, o, max(o, cl), min(o, cl), cl,
                       100000.0, 1000000.0, 0.0, 1.0, "test", d))
    for d in DAYS:
        for rank, sym in enumerate(symbols, start=1):
            c.execute("""INSERT INTO limit_up_predictions
                (predict_date, strategy, target_date, symbol, name, score,
                 rank, features_json, high_confidence, hc_prob, actual_d1_touch)
                VALUES (?,?,?,?,?,?,?,'{}',0,NULL,-1)""",
                (d, "s1", d, sym, "测试" + sym, 0.9 - rank * 0.01, rank))
    conn.commit()
    return conn


def run_case(title, position_pct, symbols):
    print("\n── %s（position_pct=%s, symbols=%s） ──" % (title, position_pct, symbols))
    conn = make_db(symbols)
    qs.load_settings = lambda: {"mode": "paper", "enabled": True,
                               "strategies": ["s1"], "top_k": len(symbols),
                               "qty": 100, "position_pct": position_pct}
    out = []
    for d in DAYS:
        r = qs.run_paper_daily(conn, "s1", date_str=d, force=True)
        out.append(r)
        print("   %s 买 %d / 卖 %d / 挂 %d  现金 %.0f 市值 %.0f 总 %.0f%s"
              % (d, len(r.get("filled") or []), len(r.get("sold") or []),
                 len(r.get("placed") or []), r.get("cash") or 0,
                 r.get("position_value") or 0, r.get("total_value") or 0,
                 ("  顺延 " + str(r.get("waiting"))) if r.get("waiting") else ""))
    return conn, out


# ── 场景 1：单标的 18% 仓位，跑通「挂单 → 次日开盘买 → 再次日开盘卖」 ──
conn, out = run_case("单标的完整闭环", 18.0, ["AAA"])
d1, d2, d3, d4 = out

check("D1 只挂单不成交", not d1["filled"] and not d1["sold"] and len(d1["placed"]) == 1)
check("D2 开盘成交 1 笔买入", len(d2["filled"]) == 1, d2["filled"])
check("D2 卖出 0 笔（T+1 不能当日卖）", len(d2["sold"]) == 0, d2["sold"])
check("D3 卖出 1 笔（T+1 制度生效）", len(d3["sold"]) == 1, d3["sold"])

buy_px = d2["filled"][0]["price"]
buy_qty = d2["filled"][0]["qty"]
check("买入价 = D2 开盘价 11.00", abs(buy_px - 11.00) < 1e-6, buy_px)
check("股数 = 预算(18万) ÷ 11 取整到百股 = 16300", buy_qty == 16300, buy_qty)

sell = d3["sold"][0]
check("卖出价 = D3 开盘价 12.00", abs(sell["price"] - 12.00) < 1e-6, sell["price"])
exp_pnl = round((12.00 - 11.00) * 16300, 2)
check("配对 pnl 正确（%.2f）" % exp_pnl, abs(sell["pnl"] - exp_pnl) < 0.01, sell["pnl"])
check("pnl_pct = +9.09%", abs(sell["pnl_pct"] - 9.091) < 0.01, sell["pnl_pct"])

check("现金全程非负", all((r.get("cash") or 0) >= -1e-6 for r in out),
      [r.get("cash") for r in out])
check("D3 已卖空故市值归 0", abs(d3["position_value"]) < 0.01, d3["position_value"])
check("D3 权益守恒（现金+市值 = 总权益）",
      abs((d3["cash"] + d3["position_value"]) - d3["total_value"]) < 0.01,
      d3["total_value"])
check("D3 已实现盈亏 +16300（1,016,300）", abs(d3["total_value"] - 1016300) < 0.01,
      d3["total_value"])

# ── 第 2 个完整周期：验证「回款能供养下一轮买入」这个死结确实解开了 ──
# 注意股数是每次按「预算 ÷ 当日实际开盘价」重算的：18万 ÷ 12.50 = 14400 股
check("D4 成交 D3 挂出的单（次日开盘 12.50）",
      len(d4["filled"]) == 1 and abs(d4["filled"][0]["price"] - 12.50) < 1e-6,
      d4["filled"])
check("D4 股数按新开盘价重算（18万 ÷ 12.50 = 14400）",
      d4["filled"][0]["qty"] == 14400, d4["filled"][0]["qty"])
check("D4 市值按 D4 收盘价 mark（13.20 × 14400 = 190,080）",
      abs(d4["position_value"] - 13.20 * 14400) < 0.01, d4["position_value"])
check("D4 现金 = 1,016,300 - 180,000 = 836,300",
      abs(d4["cash"] - (1016300 - 180000)) < 0.01, d4["cash"])
check("D4 现金仍非负（多轮不穿仓）", (d4["cash"] or 0) >= 0, d4["cash"])
check("D4 权益守恒（1,000,000 + 已实现 16,300 + 浮动 10,080 = 1,026,380）",
      abs((d4["cash"] + d4["position_value"]) - 1026380) < 0.01,
      d4["cash"] + d4["position_value"])

c = conn.cursor()
c.execute("SELECT action, COUNT(*) n FROM qmt_trades WHERE strategy='s1' GROUP BY action")
cnt = {r[0]: r[1] for r in c.fetchall()}
check("交易记录 = 2 买 1 卖（挂单不记成交）",
      cnt.get("BUY") == 2 and cnt.get("SELL") == 1, cnt)
c.execute("SELECT COUNT(*) FROM qmt_pending WHERE strategy='s1'")
check("不再对已持仓标的重复挂单（最终 0 笔待买入）", c.fetchone()[0] == 0)

# ── 场景 2：预算超出可用现金 → 必须顺延而不是超买 ──
conn2, out2 = run_case("现金不足时顺延（不融资）", 60.0, ["AAA", "BBB", "CCC"])
# 每只 60 万 × 3 = 180 万 > 100 万 → 只能成交 1 只，其余顺延
d2b = out2[1]
check("D2 只成交 1 只（现金只够 1 笔）", len(d2b["filled"]) == 1, d2b["filled"])
check("D2 其余 2 笔顺延等待", len(d2b["waiting"]) == 2, d2b["waiting"])
check("D2 现金未被花成负数", (d2b["cash"] or 0) >= -1e-6, d2b["cash"])
check("D2 总权益守恒（1,000,000 ± 浮动）",
      abs((d2b["cash"] + d2b["position_value"]) - d2b["total_value"]) < 0.01,
      d2b["total_value"])

n_pass = sum(1 for _, ok in RESULTS if ok)
print("\n==== %d/%d PASS ====" % (n_pass, len(RESULTS)))
for name, ok in RESULTS:
    if not ok:
        print("  FAILED:", name)
sys.exit(0 if n_pass == len(RESULTS) else 1)
