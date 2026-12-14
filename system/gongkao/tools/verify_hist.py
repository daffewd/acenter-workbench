# -*- coding: utf-8 -*-
"""核查：每个推荐岗位的历史分到底取自哪些真实记录（方向是否对得上）。

用法：python tools/verify_hist.py [topN]
输出：每个岗位的岗位方向、关联层级、预测分、以及支撑记录的明细（年度/城市/分数/方向）。
"""
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import value_engine as V      # noqa: E402
import direction as DIR       # noqa: E402

ROOT = V.ROOT


def main():
    topn = int(sys.argv[1]) if len(sys.argv) > 1 else 12
    prof = json.load(open(os.path.join(ROOT, "data", "gongkao", "profile.json"), encoding="utf-8"))
    res = V.run(prof, None, topn)
    hist_idx = V.history_index()
    idx = V.build_indexes(list(hist_idx_all()))

    print("候选 %d 个 ｜ 覆盖率 %s\n" % (
        res["all_count"], " ".join("%s=%d" % (c["level"], c["count"]) for c in res["history_coverage"])))

    for i, j in enumerate(res["top"], 1):
        h = j["hist"]
        d, jc = j.get("dept_code", ""), j.get("job_code", "")
        scheme = V.score_scheme(j.get("position_attr", ""))
        ddir = h.get("dir")
        print("=" * 108)
        print("%d. %s ｜ %s ｜ %s" % (i, j["dept_name"], j["position_name"], j.get("work_city")))
        print("   方向：%s ｜ 层级 %s ｜ 预测 %s ｜ 样本 %s ｜ 口径 %s" % (
            h.get("dir_label"), h.get("level"), h.get("pred"), h.get("samples"), scheme))
        print("   描述：%s" % (j.get("position_desc") or "")[:70])
        if h.get("note"):
            print("   ⚠ %s" % h["note"])

        if h.get("level") == "L1":
            for s in h.get("scores") or []:
                print("     L1 ← %s %s 分" % (s["exam"], s["score"]))
        else:
            # 打印该层级实际取样的记录
            key = None
            kind = V.dept_kind(j.get("dept_name", ""))
            if h["level"] == "L2":
                key = (scheme, ddir, d, j.get("agency", ""), j.get("education", ""),
                       j.get("political", ""), j.get("grassroots_years", ""))
                pool = idx["l2"].get(key, [])
            elif h["level"] == "L3":
                pool = (idx["l3city"].get((scheme, ddir, kind, j.get("work_city", "")), [])
                        or idx["l3lvl"].get((scheme, ddir, kind, j.get("work_city", "")[:2],
                                             j.get("org_level", "")), [])
                        or idx["l3prov"].get((scheme, ddir, kind, j.get("work_city", "")[:2]), []))
            elif h["level"] == "L4":
                pool = idx["l4"].get((scheme, ddir, kind), [])
            pool = pool or []
            print("     %s 取样 %d 条，前 6 条：" % (h["level"], len(pool)))
            for x in sorted(pool, key=lambda y: -y["score_first"])[:6]:
                print("       %s %-8s %-6s %s 分 ｜ %s ｜ %s" % (
                    x.get("exam_id"), (x.get("dept_name") or "")[:10],
                    (x.get("work_city") or "")[:6], x.get("score_first"),
                    (x.get("position_name") or "")[:16], x.get("_dir_label") or DIR.classify(x)[1]))


_ALL = []


def hist_idx_all():
    if _ALL:
        return _ALL
    for line in open(V.HISTORY_PATH, encoding="utf-8"):
        _ALL.append(json.loads(line))
    return _ALL


if __name__ == "__main__":
    main()
