#!/usr/bin/env python3
"""把「去年京考进面分」挂到今年的岗位上 → data/gongkao/study/bj_prev_score.json

【为什么要单独一张表】
职位代码每年重编（2027 的 119910601 和 2026 的 119910601 不是同一个岗），
所以不能 join 代码。唯一稳定的是「单位名 + 职位名」，但——

【实测匹配率（2027 京考 1446 岗 → 2026 京考 5387 行）】
  单位名命中           1149 岗  79%
  岗位名精确命中        586 岗  41%
  岗位名去尾部序号命中   726 岗  50%   ← 中间那 140 是「专业岗1/专业岗2」这类
  单位命中但岗位对不上   423 岗       其中 310 是命名漂移、253 是真换岗
说明「每个岗位都能找到去年同岗位」是假的：市教委 2027 招 3 个新岗，
2026 的 4 个岗位今年根本不招了。硬凑只会编数。

【所以分三档，不是二选一】
  position  : 单位 + 岗位名（去尾部序号）唯一命中 → 这条就是去年这个岗，最可信
  unit      : 岗位对不上，但单位在 → 给该单位当年的中位/最低/最高 + 岗位数，明确标「同单位口径」
  (无)      : 单位也没命中（机构改革改名等）→ 留空，页面显示「—」

【不做模糊匹配】实测「文字综合岗 ~0.60 综合管理岗」「建设管理岗 ~0.60 人事管理岗」
这种相似度 0.6 的配对是完全不同的岗位，按相似度并进来就是往表里灌错分。宁可留空。

用法：
  python tools/build_bj_prev_score.py                 # 2027 → 2026
  python tools/build_bj_prev_score.py --prev 2025     # 换基准年
  python tools/build_bj_prev_score.py --check         # 只打印匹配率，不写盘

⚠️ 查找表按 `bj.jsonl` 里的 job_code 索引，所以**重导北京职位表后要重跑一次**，
否则新岗位没有键、旧键还留着。进面分库更新后同理。
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
STUDY_DIR = os.path.join(ROOT, "data", "gongkao", "study")
JOBS_PATH = os.path.join(ROOT, "data", "gongkao", "provinces", "bj.jsonl")
SCORES_PATH = os.path.join(STUDY_DIR, "bj_interview_scores.json")
OUT_PATH = os.path.join(STUDY_DIR, "bj_prev_score.json")

REGION = "北京"
TAIL_NUM = re.compile(r"[0-9０-９]+$")
PAREN = re.compile(r"\([^)]*\)")


def norm(s):
    """全角括号转半角、去所有空白。空格在北京表里出现在「一级主任科员 及以下」这类。"""
    s = (s or "").strip().replace("（", "(").replace("）", ")").replace("　", " ")
    return re.sub(r"\s+", "", s)


def strip_paren(s):
    """去掉单位名里的别名，如「中共北京市委办公厅（北京市档案局）」→「中共北京市委办公厅」。

    这一步很关键：同一个单位在不同年度有时带别名有时不带，不去掉会白白漏掉一批。
    """
    return PAREN.sub("", norm(s))


def base_pos(s):
    """去掉岗位名尾部序号：「专业岗1」→「专业岗」。这是唯一敢用的归一化。"""
    return TAIL_NUM.sub("", strip_paren(s))


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def load_jobs():
    out = []
    with open(JOBS_PATH, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def build(prev_year):
    jobs = load_jobs()
    with open(SCORES_PATH, encoding="utf-8") as f:
        allrows = json.load(f)["positions"]
    rows = [r for r in allrows if str(r.get("year")) == str(prev_year)]
    if not rows:
        raise SystemExit("进面分库里没有 %s 年（现有年度：%s）"
                         % (prev_year, sorted({r.get("year") for r in allrows})))

    # ---- 去年那一届建索引（三级，从严到松）----
    by_exact = {}                   # (单位, 岗位名) -> [row]
    by_base = {}                    # (单位, 去序号岗位名) -> [row]
    by_dept = {}                    # (单位, 去序号岗位名, 内设部门) -> [row]
    by_unit = {}                    # 单位 -> [row]
    for r in rows:
        u = strip_paren(r.get("unit"))
        if not u:
            continue
        p = strip_paren(r.get("position"))
        d = strip_paren(r.get("dept"))
        by_unit.setdefault(u, []).append(r)
        by_exact.setdefault((u, p), []).append(r)
        by_base.setdefault((u, base_pos(p)), []).append(r)
        if d:
            by_dept.setdefault((u, base_pos(p), d), []).append(r)

    units = {}
    for u, rs in by_unit.items():
        scored = [x["score"] for x in rs if _num(x.get("score")) is not None]
        scored.sort()
        units[u] = {
            "positions": len(rs),
            "scored": len(scored),
            "empty": len(rs) - len(scored),
            "min": scored[0] if scored else None,
            "median": scored[len(scored) // 2] if scored else None,
            "max": scored[-1] if scored else None,
            "headcount": sum(int(x.get("headcount") or 0) for x in rs),
        }

    def pick(hits):
        """从候选里定一条：只有 1 条，或者多条但分数全相同（值一样就不算歧义）。"""
        if not hits:
            return None
        if len(hits) == 1:
            return hits[0]
        vals = {_num(x.get("score")) for x in hits}
        if len(vals) == 1:
            return hits[0]
        return None

    items = {}
    n_pos = n_pre = n_dept = n_unit = n_none = n_multi = 0
    for j in jobs:
        code = (j.get("job_code") or "").strip()
        if not code:
            continue
        u = strip_paren(j.get("dept_name"))
        raw_pos = strip_paren(j.get("position_name"))
        pos = base_pos(raw_pos)
        dept = strip_paren(j.get("agency"))

        r = pick(by_exact.get((u, raw_pos)))
        how = "exact"
        if r is None:
            r = pick(by_base.get((u, pos)))
            how = "base"
        if r is None and dept:
            r = pick(by_dept.get((u, pos, dept)))
            how = "dept"
        if r is None and by_base.get((u, pos)):
            n_multi += 1

        rec = None
        if r is not None:
            sc = _num(r.get("score"))
            rec = {
                "level": "position",
                "score": sc,
                "empty": r.get("empty") is True or sc is None,
                "year": prev_year,
                "position": r.get("position"),
                "dept": r.get("dept"),
                "headcount": r.get("headcount"),
                "applicants": r.get("applicants"),
            }
            n_pos += 1
            if how == "base":
                rec["normalized"] = True        # 靠去序号才命中，页面标一下
                n_pre += 1
            elif how == "dept":
                rec["normalized"] = True
                rec["by_dept"] = True           # 靠内设部门才定下来
                n_dept += 1

        if rec is None:
            ust = units.get(u)
            if ust:
                rec = {
                    "level": "unit",
                    "score": ust["median"],
                    "min": ust["min"],
                    "max": ust["max"],
                    "unit_positions": ust["positions"],
                    "unit_scored": ust["scored"],
                    "unit_headcount": ust["headcount"],
                    "year": prev_year,
                    "ambiguous": bool(by_base.get((u, pos))),
                }
                n_unit += 1
            else:
                n_none += 1
        if rec:
            items[code] = rec

    total = len(jobs)
    return {
        "ok": True,
        "region": REGION,
        "exam": "2027京考",
        "prev_year": prev_year,
        "source": {
            "jobs": "data/gongkao/provinces/bj.jsonl",
            "scores": "data/gongkao/study/bj_interview_scores.json",
            "kind": "按「单位名称 + 职位名称」跨年匹配（职位代码每年重编，不能 join）",
        },
        "field_note": {
            "level=position": "单位名 + 岗位名在去年唯一命中 —— 就是去年这个岗",
            "level=unit": "岗位对不上但单位在 —— 给该单位去年的中位分，不是这个岗的分",
            "score": "position 档是该岗位去年的进面分；unit 档是单位中位分，两者不能混着比",
            "empty": "去年该岗位无人进面（不是 0 分）",
            "normalized": "岗位名去掉尾部序号后才命中（专业岗1 ← 专业岗）",
            "by_dept": "同单位同前缀有多个岗位，靠内设部门才定下来",
            "ambiguous": "去年同单位下有多个同前缀岗位且分数不同，无法确定，已退到单位口径",
        },
        "stats": {
            "total": total,
            "position": n_pos,
            "position_by_normalize": n_pre,
            "position_by_dept": n_dept,
            "unit": n_unit,
            "none": n_none,
            "ambiguous": n_multi,
            "position_rate": round(n_pos / total, 3) if total else 0,
            "any_rate": round((n_pos + n_unit) / total, 3) if total else 0,
        },
        "units": units,
        "items": items,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prev", type=int, default=2026, help="基准年份，默认 2026（去年）")
    ap.add_argument("--check", action="store_true", help="只打印匹配率，不写盘")
    args = ap.parse_args()

    out = build(args.prev)
    s = out["stats"]
    print("2027 京考 %d 个岗位 → %d 年进面分" % (s["total"], args.prev))
    print("  岗位级命中（去年就是这个岗）  %4d  %.0f%%（其中靠去序号 %d）"
          % (s["position"], s["position_rate"] * 100, s["position_by_normalize"]))
    print("  单位级兜底（同单位但不是同岗）  %4d  %.0f%%"
          % (s["unit"], s["unit"] / s["total"] * 100))
    print("  完全对不上                    %4d  %.0f%%"
          % (s["none"], s["none"] / s["total"] * 100))
    if s["ambiguous"]:
        print("  （其中 %d 个因去年有多个同前缀岗位而退到单位口径）" % s["ambiguous"])
    print("  合计有数                      %4d  %.0f%%"
          % (s["position"] + s["unit"], s["any_rate"] * 100))

    if args.check:
        print("\n--check：不写盘")
        return 0
    os.makedirs(STUDY_DIR, exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("\n写入 %s（%.0f KB）" % (OUT_PATH, os.path.getsize(OUT_PATH) / 1024))
    return 0


if __name__ == "__main__":
    sys.exit(main())
