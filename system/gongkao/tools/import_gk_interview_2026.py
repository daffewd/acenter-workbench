#!/usr/bin/env python3
"""导入「2026 国考面试人员名单」→ data/gongkao/import/gk_interview_2026.json

【这份表的真正价值】
名单是逐人一行的（11.3 万人），但每行都带着该职位的「最低面试分数」——
这是**官方**给的岗位级进面分，比培训机构整理的二手表权威。
所以本脚本只做一件事：按职位代码聚合成岗位级，得到
  「7300 个职位 × 最低面试分 × 实际进面人数」。

【隐私】
原表有姓名和准考证号。这里是公开名单，但**没有理由**把 11 万人的
姓名/考号抄进我的本地库 —— 聚合时只保留机关/司局/职位/分数/人数，
姓名与准考证号一律丢弃。要核对原文请直接开原表。

用法：
  python tools/import_gk_interview_2026.py
  python tools/import_gk_interview_2026.py --file "...xlsx" --top 30
"""
import argparse
import json
import os
import re
import statistics
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
OUT_PATH = os.path.join(ROOT, "data", "gongkao", "import", "gk_interview_2026.json")

DEFAULT_FILE = r"D:/Cdata/Desktop/京考/中央机关及其直属机构2026年度考试录用公务员面试人员名单.xlsx"
YEAR = 2026

# 原表列序：准考证号 / 姓名 / 招录机关 / 部门代码 / 用人司局 / 招考职位 / 职位代码 / 最低面试分数
COL_PAPER, COL_NAME, COL_ORG, COL_ORGCODE, COL_BUREAU, COL_POS, COL_CODE, COL_SCORE = range(8)


def _s(v):
    return "" if v is None else re.sub(r"\s+", " ", str(v)).strip()


def _f(v):
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=DEFAULT_FILE)
    ap.add_argument("--top", type=int, default=12, help="打印人数最多的机关条数")
    args = ap.parse_args()
    if not os.path.isfile(args.file):
        raise SystemExit("找不到文件：%s" % args.file)

    import openpyxl
    wb = openpyxl.load_workbook(args.file, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    ws.reset_dimensions()

    by_code = {}
    people = 0
    dropped = 0
    for i, r in enumerate(ws.iter_rows(values_only=True)):
        if i == 0:
            continue
        if not r or len(r) <= COL_SCORE:
            dropped += 1
            continue
        code = _s(r[COL_CODE])
        if not code:
            dropped += 1
            continue
        people += 1
        cur = by_code.get(code)
        if cur is None:
            cur = {
                "code": code,
                "org": _s(r[COL_ORG]),
                "org_code": _s(r[COL_ORGCODE]),
                "bureau": _s(r[COL_BUREAU]),
                "position": _s(r[COL_POS]),
                "min_score": _f(r[COL_SCORE]),
                "people": 0,
            }
            by_code[code] = cur
        cur["people"] += 1
    wb.close()

    rows = sorted(by_code.values(), key=lambda x: (-x["people"], x["code"]))
    scores = [r["min_score"] for r in rows if r["min_score"] is not None]
    scores_sorted = sorted(scores)

    def pick(p):
        if not scores_sorted:
            return None
        k = max(0, min(len(scores_sorted) - 1, int(round((len(scores_sorted) - 1) * p))))
        return round(scores_sorted[k], 2)

    by_org = {}
    for r in rows:
        g = by_org.setdefault(r["org"], {"name": r["org"], "positions": 0, "people": 0, "scores": []})
        g["positions"] += 1
        g["people"] += r["people"]
        if r["min_score"] is not None:
            g["scores"].append(r["min_score"])
    orgs = []
    for g in by_org.values():
        sc = g.pop("scores")
        if sc:
            g["min_score"] = round(min(sc), 2)
            g["median"] = round(statistics.median(sc), 2)
            g["max_score"] = round(max(sc), 2)
        else:
            g["min_score"] = g["median"] = g["max_score"] = None
        orgs.append(g)
    orgs.sort(key=lambda x: -x["people"])

    payload = {
        "year": YEAR,
        "exam": "中央机关及其直属机构%d年度考试录用公务员（国考）" % YEAR,
        "source": {
            "file": os.path.basename(args.file),
            "kind": "官方《面试人员名单》，按职位代码聚合成岗位级",
            "privacy": "原表含姓名/准考证号，聚合时已丢弃，本文件只保留机关/职位/分数/人数",
            "rows": people + dropped,
            "people": people,
        },
        "count": len(rows),
        "org_count": len(orgs),
        "people": people,
        "dropped": dropped,
        "dist": {
            "min": round(scores_sorted[0], 2) if scores_sorted else None,
            "p25": pick(0.25), "median": pick(0.5), "p75": pick(0.75),
            "p90": pick(0.9), "max": round(scores_sorted[-1], 2) if scores_sorted else None,
        },
        "by_org": orgs,
        "positions": rows,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }

    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    tmp = OUT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(payload, f, ensure_ascii=False, indent=0)
    os.replace(tmp, OUT_PATH)

    d = payload["dist"]
    print("[聚合] %d 人 → %d 个职位 / %d 个招录机关（丢弃空行 %d）" % (people, len(rows), len(orgs), dropped))
    print("[分布] 最低面试分 最低 %.2f｜P25 %.2f｜中位 %.2f｜P75 %.2f｜P90 %.2f｜最高 %.2f"
          % (d["min"], d["p25"], d["median"], d["p75"], d["p90"], d["max"]))
    print("[进面人数最多的机关]")
    for g in orgs[:args.top]:
        print("   %-16s %3d 职位 / %4d 人 / 进面分中位 %s" % (g["name"][:16], g["positions"], g["people"], g["median"]))
    print("[写入] %s  %.0f KB" % (OUT_PATH, os.path.getsize(OUT_PATH) / 1024))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
