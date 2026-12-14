#!/usr/bin/env python3
"""导入「京考近三年进面分」→ data/gongkao/study/bj_interview_scores.json

【这份数据为什么重要】
官方从不公布岗位级进面分（只发分层合格线 + 首批进面名单 + 调剂表），
所以之前「这个岗位要考多少分」一直只能空着。这份表是编外整理稿，
但它是**逐岗位的「进入该职位面试最低分数」**：2024/2025/2026 三年、5400+ 个岗位，
已经比任何合格线都更接近「要考多少分」这个问题的答案。

【口径要写清楚，别让人误读】
- 进面分 = 该职位最后一名进面者的笔试总分，由招录机关按面试比例切出来的；
  它不是合格线，也不代表「考到就稳」，只是「考不到就一定进不去」。
- 三年里有 389 条是「无人进面」（`empty=true`）——通常是岗位条件太窄没人报名，
  或者报名者都没过合格线。这不是 0 分，页面必须显示「无人进面」而不是 0。
- 2026 那张表额外带了「报名最后1天审核通过人数」，可以算报录比。

【字段不齐是常态】
2024 有 `区`（市直/城区/郊区）、2025 只有 6 列（没层级没区）、2026 有层级没区。
所以这里不做「凑齐」的假补：缺就留空，前端按缺省显示。

用法：
  python tools/import_bj_interview_scores.py
  python tools/import_bj_interview_scores.py --file "D:/Cdata/Desktop/京考/京考近三年进面分.xlsx"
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
OUT_PATH = os.path.join(ROOT, "data", "gongkao", "study", "bj_interview_scores.json")

DEFAULT_FILE = r"D:/Cdata/Desktop/京考/京考近三年进面分.xlsx"

# 表头可能带换行和括号注释，统一成「去空白」再匹配
HEAD_MAP = {
    "职位代码": "code",
    "单位名称": "unit",
    "报考单位": "unit",
    "用人部门": "dept",
    "职位名称": "position",
    "报考职位": "position",
    "职位层级": "level",
    "职位类别": "category",
    "招考人数": "headcount",
    "区": "district",
    "面试类别": "round",
}
HEAD_EXACT = {
    "进入该职位面试最低分数": "score",
    "进入该岗位最低进面分": "score",
    "进入面试最低分数": "score",
}
HEAD_PREFIX = [
    ("面试人数与计划录用", "ratio"),
    ("面试比例", "ratio"),
    ("报名最后1天审核通过人数", "applicants"),
]

EMPTY_WORDS = {"无", "无人进面", "—", "-", "/", ""}


def _norm(h):
    if h is None:
        return ""
    return re.sub(r"\s+", "", str(h))


def _map_headers(hdr):
    """表头 → {列索引: 字段名}。按名字映射，不按位置，三年表结构不同也不怕。"""
    out = {}
    for i, h in enumerate(hdr):
        n = _norm(h)
        if not n:
            continue
        if n in HEAD_EXACT:
            out[i] = HEAD_EXACT[n]
            continue
        if n in HEAD_MAP:
            out[i] = HEAD_MAP[n]
            continue
        for pref, field in HEAD_PREFIX:
            if n.startswith(pref):
                out[i] = field
                break
    return out


def _to_float(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace("\n", "").replace(" ", "")
    if s in EMPTY_WORDS:
        return None
    m = re.match(r"^-?\d+(?:\.\d+)?$", s)
    return float(s) if m else None


def _to_int(v):
    f = _to_float(v)
    return int(f) if f is not None else None


def _s(v):
    if v is None:
        return ""
    return re.sub(r"\s+", " ", str(v)).strip()


def load_rows(path):
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rows, skipped = [], []
    for ws in wb.worksheets:
        name = ws.title
        m = re.match(r"(\d{4})", name)
        if not m:
            skipped.append("%s（不是年度表）" % name)
            continue
        year = int(m.group(1))
        ws.reset_dimensions()
        all_rows = list(ws.iter_rows(values_only=True))
        # 表头不一定在第 1 行：找第一行里含「职位代码」的
        hi = None
        for i, r in enumerate(all_rows[:6]):
            if r and any(_norm(c) == "职位代码" for c in r):
                hi = i
                break
        if hi is None:
            skipped.append("%s（找不到表头）" % name)
            continue
        cols = _map_headers(all_rows[hi])
        if "code" not in cols.values() or "score" not in cols.values():
            skipped.append("%s（缺 职位代码 / 进面分）" % name)
            continue
        n_ok = 0
        for r in all_rows[hi + 1:]:
            if not r:
                continue
            rec = {"year": year}
            for i, field in cols.items():
                rec[field] = r[i] if i < len(r) else None
            code = _s(rec.get("code"))
            if not code:
                continue
            raw_score = rec.get("score")
            score = _to_float(raw_score)
            empty = score is None
            item = {
                "year": year,
                "code": code,
                "unit": _s(rec.get("unit")),
                "dept": _s(rec.get("dept")),
                "position": _s(rec.get("position")),
                "level": _s(rec.get("level")),
                "category": _s(rec.get("category")),
                "headcount": _to_int(rec.get("headcount")),
                "ratio": _s(rec.get("ratio")),
                "score": score,
                "empty": empty,
            }
            # 只有 2026 表有报名人数；2024 表有「区」
            if "applicants" in cols.values():
                item["applicants"] = _to_int(rec.get("applicants"))
            if _s(rec.get("district")):
                item["district"] = _s(rec.get("district"))
            if _s(rec.get("round")):
                item["round"] = _s(rec.get("round"))
            rows.append(item)
            n_ok += 1
        print("[读取] %s：%d 行 → %d 条岗位" % (name, len(all_rows) - hi - 1, n_ok))
    wb.close()
    for s in skipped:
        print("[跳过]", s)
    return rows


def _dist(vals):
    """分位数（最近秩法，不插值）—— 用来说明「大概多少分能进面」。"""
    if not vals:
        return {}
    v = sorted(vals)

    def pick(p):
        k = max(0, min(len(v) - 1, int(round((len(v) - 1) * p))))
        return v[k]

    return {"min": round(v[0], 2), "p25": round(pick(0.25), 2), "median": round(pick(0.5), 2),
            "p75": round(pick(0.75), 2), "p90": round(pick(0.9), 2), "max": round(v[-1], 2)}


def summarize(rows):
    years = []
    for y in sorted({r["year"] for r in rows}):
        sub = [r for r in rows if r["year"] == y]
        scored = [r["score"] for r in sub if not r["empty"]]
        item = {
            "year": y,
            "total": len(sub),
            "scored": len(scored),
            "empty": len(sub) - len(scored),
            "dist": _dist(scored),
        }
        # 按层级 / 区 分组中位数（缺字段的年度就是空，不硬凑）
        for key, label in (("level", "by_level"), ("district", "by_district"), ("category", "by_category")):
            grp = {}
            for r in sub:
                g = r.get(key) or ""
                if not g or r["empty"]:
                    continue
                grp.setdefault(g, []).append(r["score"])
            if grp:
                item[label] = [{"name": k, "count": len(v), "median": round(statistics.median(v), 2),
                                "min": round(min(v), 2), "max": round(max(v), 2)}
                               for k, v in sorted(grp.items(), key=lambda x: -len(x[1]))]
        years.append(item)
    return years


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=DEFAULT_FILE)
    args = ap.parse_args()
    if not os.path.isfile(args.file):
        raise SystemExit("找不到文件：%s" % args.file)

    rows = load_rows(args.file)
    if not rows:
        raise SystemExit("没解析出任何岗位，检查表头")

    # 同一职位代码同一年重复出现 → 保留第一条（表里偶有合计行/重复行）
    seen = {}
    for r in rows:
        key = (r["year"], r["code"])
        if key not in seen:
            seen[key] = r
    rows = list(seen.values())
    print("[去重] 唯一(年,职位代码) %d 条" % len(rows))

    years = summarize(rows)
    payload = {
        "region": "北京",
        "exam": "北京市各级机关考试录用公务员（市考）",
        "source": {
            "file": os.path.basename(args.file),
            "sheets": sorted({str(r["year"]) for r in rows}),
            "kind": "编外整理（逐岗位「进入该职位面试最低分数」）",
            "note": "不是官方发布；官方只发分层合格线与进面名单，不发岗位进面分。",
        },
        "field_note": {
            "score": "该职位最后一名进入面试者的笔试总分；`empty=true` 表示当年「无人进面」，不是 0 分",
            "headcount": "招考人数",
            "applicants": "报名最后 1 天审核通过人数（仅 2026 表有），可算报录比",
        },
        "count": len(rows),
        "years": years,
        "positions": sorted(rows, key=lambda r: (r["year"], r["code"])),
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }

    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    tmp = OUT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(payload, f, ensure_ascii=False, indent=0)
    os.replace(tmp, OUT_PATH)

    for y in years:
        d = y["dist"]
        print("[统计] %d：%d 岗（有分 %d / 无人进面 %d）｜中位 %.2f｜P25 %.2f / P75 %.2f / 最高 %.2f"
              % (y["year"], y["total"], y["scored"], y["empty"], d["median"], d["p25"], d["p75"], d["max"]))
    print("[写入] %s  %.1f KB" % (OUT_PATH, os.path.getsize(OUT_PATH) / 1024))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
