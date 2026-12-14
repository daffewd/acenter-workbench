# -*- coding: utf-8 -*-
"""events · M0 联通性探测。

逐项检查五类数据源，打印状态与解析条数：
  1. RSSHub        新闻联播（默认公共镜像）
  2. 东财·宏观     指标库（每个 reportName 单独报）
  3. 东财·日历     发布日历（只看中国）
  4. 世界银行      出生率/死亡率等年度指标（第三方）
  5. 官方机器接口   年末人口/城镇化率/城镇调查失业率（经 AKShare）

用法：
  python probe.py              # 全量探测
  python probe.py --json       # 机器可读输出
"""
from __future__ import annotations

import io
import json
import os
import sys
import time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import fetch_akshare as fa     # noqa: E402
import fetch_eastmoney as fe   # noqa: E402
import fetch_worldbank as fw   # noqa: E402
import fetch_xwlb as fx         # noqa: E402
from metrics import METRICS     # noqa: E402

GREEN, RED, YELLOW, DIM, RESET = "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[0m"


def probe_rsshub(endpoint: str | None = None) -> dict:
    t0 = time.time()
    try:
        eps = fx.fetch(endpoint)
        total_items = sum(e["item_count"] for e in eps)
        sample = eps[0] if eps else {}
        return {
            "source": "RSSHub", "ok": True,
            "endpoint": endpoint or fx.DEFAULT_ENDPOINT + fx.ROUTE,
            "episodes": len(eps),
            "items": total_items,
            "latest": sample.get("d"),
            "latest_count": sample.get("item_count"),
            "latest_dur": sample.get("total_dur"),
            "seconds": round(time.time() - t0, 2),
            "note": f"最新一期 {sample.get('d')} 共 {sample.get('item_count')} 条正片",
        }
    except Exception as e:                       # noqa: BLE001
        return {"source": "RSSHub", "ok": False,
                "endpoint": endpoint or fx.DEFAULT_ENDPOINT + fx.ROUTE,
                "error": f"{type(e).__name__}: {e}",
                "seconds": round(time.time() - t0, 2)}


def probe_metrics() -> dict:
    t0 = time.time()
    items = []
    ok = 0
    targets = [m for m in METRICS if m.get("source") == "eastmoney"]
    for m in targets:
        t1 = time.time()
        try:
            pts = fe.fetch_metric(m)
            latest = pts[-1] if pts else None
            items.append({
                "code": m["code"], "name": m["name"], "ok": True,
                "report": m["report_name"],
                "points": len(pts),
                "latest_period": latest["period"] if latest else None,
                "latest_value": latest["value"] if latest else None,
                "latest_yoy": latest["yoy"] if latest else None,
                "verify": m["verify"],
                "seconds": round(time.time() - t1, 2),
            })
            ok += 1
        except Exception as e:                   # noqa: BLE001
            items.append({"code": m["code"], "name": m["name"], "ok": False,
                          "report": m["report_name"],
                          "error": f"{type(e).__name__}: {e}",
                          "seconds": round(time.time() - t1, 2)})
    return {"source": "东方财富·宏观", "ok": ok == len(targets),
            "ok_count": ok, "total": len(targets), "items": items,
            "seconds": round(time.time() - t0, 2)}


def probe_worldbank() -> dict:
    t0 = time.time()
    items = []
    ok = 0
    targets = [m for m in METRICS if m.get("source") == "worldbank"]
    for m in targets:
        t1 = time.time()
        try:
            pts = fw.fetch_series(m["report_name"])
            latest = pts[-1] if pts else None
            items.append({
                "code": m["code"], "name": m["name"], "ok": True,
                "report": m["report_name"], "points": len(pts),
                "latest_period": latest["period"] if latest else None,
                "latest_value": latest["value"] if latest else None,
                "verify": m["verify"],
                "seconds": round(time.time() - t1, 2),
            })
            ok += 1
        except Exception as e:                   # noqa: BLE001
            items.append({"code": m["code"], "name": m["name"], "ok": False,
                          "report": m["report_name"],
                          "error": f"{type(e).__name__}: {e}",
                          "seconds": round(time.time() - t1, 2)})
    return {"source": "世界银行", "ok": ok == len(targets),
            "ok_count": ok, "total": len(targets), "items": items,
            "seconds": round(time.time() - t0, 2)}


def probe_statsgov() -> dict:
    """官方机器接口（经 AKShare）：人口 / 城镇化率 / 城镇调查失业率。"""
    t0 = time.time()
    if not fa.available():
        return {"source": "官方机器接口", "ok": False,
                "error": "未安装 AKShare（可选依赖）：pip install akshare",
                "seconds": round(time.time() - t0, 2)}
    items = []
    ok = 0
    try:
        pop = fa.fetch_population_annual()
        items.append({"code": "population", "name": "年末总人口", "ok": True,
                      "report": "官方年度数据 › 人口 › 总人口",
                      "points": len(pop["total"]),
                      "latest_period": pop["total"][-1]["period"],
                      "latest_value": pop["total"][-1]["value"],
                      "verify": "ok"})
        ok += 1
    except Exception as e:                       # noqa: BLE001
        items.append({"code": "population", "name": "年末总人口", "ok": False,
                      "error": f"{type(e).__name__}: {e}"})
    try:
        pts = fa.fetch_urban_unemployment()
        items.append({"code": "unemployment_cn", "name": "城镇调查失业率", "ok": True,
                      "report": "官方月度数据 › 城镇调查失业率",
                      "points": len(pts),
                      "latest_period": pts[-1]["period"] if pts else None,
                      "latest_value": pts[-1]["value"] if pts else None,
                      "verify": "ok"})
        ok += 1
    except Exception as e:                       # noqa: BLE001
        items.append({"code": "unemployment_cn", "name": "城镇调查失业率", "ok": False,
                      "error": f"{type(e).__name__}: {e}"})
    return {"source": "官方机器接口", "ok": ok == len(items),
            "ok_count": ok, "total": len(items), "items": items,
            "seconds": round(time.time() - t0, 2)}


def probe_calendar() -> dict:
    t0 = time.time()
    try:
        evs = fe.fetch_calendar()
        future = [e for e in evs if e["start_at"] >= time.strftime("%Y-%m-%d")]
        return {"source": "东方财富·日历", "ok": True,
                "total": len(evs), "future": len(future),
                "next": future[0] if future else None,
                "seconds": round(time.time() - t0, 2)}
    except Exception as e:                       # noqa: BLE001
        return {"source": "东方财富·日历", "ok": False,
                "error": f"{type(e).__name__}: {e}",
                "seconds": round(time.time() - t0, 2)}


def main() -> int:
    as_json = "--json" in sys.argv
    results = {
        "rsshub": probe_rsshub(),
        "metrics": probe_metrics(),
        "calendar": probe_calendar(),
        "worldbank": probe_worldbank(),
        "statsgov": probe_statsgov(),
    }
    if as_json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0 if all(r["ok"] for r in results.values()) else 1

    print("=" * 66)
    print("events · 数据源联通性探测")
    print("=" * 66)

    r = results["rsshub"]
    mark = f"{GREEN}OK{RESET}" if r["ok"] else f"{RED}FAIL{RESET}"
    print(f"\n[{mark}] RSSHub · 新闻联播  {DIM}{r['endpoint']}{RESET}")
    if r["ok"]:
        print(f"       {r['episodes']} 期 / {r['items']} 条正片，{r['note']}，{r['seconds']}s")
    else:
        print(f"       {RED}{r['error']}{RESET}")

    m = results["metrics"]
    mark = f"{GREEN}OK{RESET}" if m["ok"] else f"{YELLOW}PARTIAL{RESET}"
    print(f"\n[{mark}] 东方财富 · 宏观指标  {m['ok_count']}/{m['total']} 报表可用，{m['seconds']}s")
    for it in m["items"]:
        if it["ok"]:
            yoy = f" 同比 {it['latest_yoy']}" if it.get("latest_yoy") is not None else ""
            flag = "" if it["verify"] == "ok" else f" {YELLOW}(未交叉验证){RESET}"
            print(f"       {GREEN}·{RESET} {it['name']:<22} {it['report']:<28} "
                  f"{it['points']:>3} 期 | 最新 {it['latest_period']} = {it['latest_value']}{yoy}{flag}")
        else:
            print(f"       {RED}·{RESET} {it['name']:<22} {it['report']:<28} {RED}{it['error']}{RESET}")

    c = results["calendar"]
    mark = f"{GREEN}OK{RESET}" if c["ok"] else f"{RED}FAIL{RESET}"
    print(f"\n[{mark}] 东方财富 · 发布日历（中国）  {c.get('total', 0)} 条，"
          f"其中未到期 {c.get('future', 0)} 条，{c['seconds']}s")
    if c["ok"] and c.get("next"):
        n = c["next"]
        print(f"       下一个：{n['start_at']}  {n['name']}")
    elif not c["ok"]:
        print(f"       {RED}{c['error']}{RESET}")

    for key, label in (("worldbank", "世界银行 · 年度指标"),
                       ("statsgov", "官方机器接口 · 人口/失业率")):
        s = results[key]
        mark = f"{GREEN}OK{RESET}" if s["ok"] else f"{RED}FAIL{RESET}"
        print(f"\n[{mark}] {label}  {s.get('ok_count', 0)}/{s.get('total', 0)} 项，{s['seconds']}s")
        for it in s.get("items", []):
            if it.get("ok"):
                flag = "" if it.get("verify") == "ok" else f" {YELLOW}(未交叉验证){RESET}"
                print(f"       {GREEN}·{RESET} {it['name']:<22} {it['report']:<28} "
                      f"{it.get('points', 0):>3} 期 | 最新 {it.get('latest_period')} = "
                      f"{it.get('latest_value')}{flag}")
            else:
                print(f"       {RED}·{RESET} {it['name']:<22} {RED}{it.get('error')}{RESET}")
        if not s.get("items") and s.get("error"):
            print(f"       {RED}{s['error']}{RESET}")

    allok = all(r["ok"] for r in results.values())
    print("\n" + "=" * 66)
    print(f"{GREEN}全部通过{RESET}" if allok else f"{YELLOW}有源未通过{RESET}")
    print("=" * 66)
    return 0 if allok else 1


if __name__ == "__main__":
    raise SystemExit(main())
