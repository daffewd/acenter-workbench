# -*- coding: utf-8 -*-
"""
构建专业目录（major_catalog.json）。

思路：**职位表实测类名** ∪ **手工关键词表** → 合并成统一的「类名 → 成员专业关键词」映射。

- 实测类名保证「职位表里真正出现过的类」全部可被识别（不会漏类）；
- 手工关键词表提供类的成员专业（教育部目录口径）；
- 未被手工覆盖的类，自动回退为「类名去掉『类』字」作关键词。

产物：data/gongkao/import/major_catalog.json

用法：
    python tools/build_major_catalog.py
"""
import json
import os
import re
import sys
from collections import Counter

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
IMPORT_DIR = os.path.join(ROOT, "data", "gongkao", "import")
REF_PATH = os.path.join(ROOT, "system", "gongkao", "data_ref", "major_class_keywords.json")

# 类名前缀噪声（职位表里常见的限定语）
PREFIX = re.compile(
    r"^(大学本科[：:]?|大学本科|以本科专业报考[：:]|本科专业为|本科专业[：:]|"
    r"本科生招收|硕士研究生所学专业限|且本科所学专业限|或研究生专业为|"
    r"硕士专业[：:]?|博士专业[：:]?|研究生[：:]|硕士[：:]|博士[：:]|本科[：:]|专科[：:]|须为|限)"
)

# 自动兜底类名里的解析残渣（**只对 auto 类生效**，绝不能误伤
#   「经济学门类」这类 manual-category，也不能误伤含「及」的合法类名
#   如「动力工程及工程热物理类」）。
AUTO_NOISE = re.compile(r"等|学科门类|或|[、，,:：()（）]")


def clean_class_name(raw):
    """把职位表里的类名片段洗成规范类名。"""
    s = raw.strip().strip("（）()").strip()
    s = PREFIX.sub("", s).strip()
    s = re.sub(r"^[0-9]{2,4}", "", s).strip()      # 去教育部分科代码前缀 0203 / 0809
    s = re.sub(r"[（(].*$", "", s).strip()          # 去括号补充说明
    return s


def split_major(text):
    """把专业串切成片段。"""
    return [p for p in re.split(r"[、,，;；/]+", text or "") if p.strip()]


def main():
    rows = [json.loads(l) for l in open(os.path.join(IMPORT_DIR, "positions.jsonl"), encoding="utf-8")]
    ref = json.load(open(REF_PATH, encoding="utf-8"))
    manual = ref["classes"]
    manual_conf = ref.get("confidence", {})
    categories = ref.get("categories", {})

    # ── 1. 实测类名统计 ──
    observed = Counter()
    for r in rows:
        for seg in split_major(r["major"]):
            s = clean_class_name(seg)
            if s.endswith("类") and 2 <= len(s) <= 14:
                observed[s] += 1
            elif s.endswith("门类") and 2 <= len(s) <= 14:
                observed[s] += 1

    # ── 2. 合并 ──
    classes = {}
    for name, kw in manual.items():
        classes[name] = {"keywords": kw, "source": "manual",
                         "confidence": manual_conf.get(name, "high"), "count": observed.get(name, 0)}
    # 门类：关键词 = 其下所有类关键词的并集
    for cat, members in categories.items():
        kws = []
        for m in members:
            kws.extend(manual.get(m, []))
        classes[cat] = {"keywords": sorted(set(kws)), "source": "manual-category",
                        "confidence": manual_conf.get(cat, "high"), "count": observed.get(cat, 0)}

    auto_added = []
    auto_skipped = []
    for name, cnt in observed.items():
        if name in classes:
            continue
        if AUTO_NOISE.search(name):
            auto_skipped.append((cnt, name))
            continue
        base = name[:-1] if name.endswith("类") else name.replace("门类", "")
        classes[name] = {"keywords": [base] if len(base) >= 2 else [],
                         "source": "auto", "confidence": "auto", "count": cnt}
        auto_added.append((cnt, name))

    # ── 3. 覆盖率统计（按引用次数加权）──
    total_refs = sum(observed.values())
    manual_refs = sum(cnt for name, cnt in observed.items()
                      if classes.get(name, {}).get("source", "").startswith("manual"))
    auto_refs = total_refs - manual_refs

    out = {
        "_meta": ref["_meta"],
        "source_positions": len(rows),
        "class_count": len(classes),
        "classes": classes,
        "categories": categories,
        "stats": {
            "observed_class_names": len(observed),
            "total_class_refs": total_refs,
            "manual_covered_refs": manual_refs,
            "auto_fallback_refs": auto_refs,
            "manual_coverage_pct": round(100 * manual_refs / total_refs, 2) if total_refs else 0,
            "auto_added_count": len(auto_added),
            "auto_added_top": sorted(auto_added, reverse=True)[:20],
            "auto_skipped_count": len(auto_skipped),
            "auto_skipped_refs": sum(c for c, _ in auto_skipped),
            "auto_skipped": sorted(auto_skipped, reverse=True)[:20],
        },
    }
    dst = os.path.join(IMPORT_DIR, "major_catalog.json")
    json.dump(out, open(dst, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    st = out["stats"]
    print("产物:", dst)
    print("类目总数        :", out["class_count"], "（手工", len(manual), "+ 门类", len(categories),
          "+ 自动兜底", st["auto_added_count"], "）")
    print("实测出现的类名  :", st["observed_class_names"], "种，合计引用", st["total_class_refs"], "次")
    print("手工覆盖引用    : %d 次（%.2f%%）" % (st["manual_covered_refs"], st["manual_coverage_pct"]))
    print("自动兜底引用    : %d 次（%.2f%%）" % (st["auto_fallback_refs"], 100 - st["manual_coverage_pct"]))
    print("剔除解析残渣    : %d 个类名 / %d 次引用（含「等 / 学科门类 / 或 / 括号」的 auto 类）"
          % (st["auto_skipped_count"], st["auto_skipped_refs"]))
    if st["auto_added_top"]:
        print("\n自动兜底里引用最高的类（关键词可能不准，需关注）：")
        for cnt, name in st["auto_added_top"][:12]:
            print("   %5d  %-24s → 关键词 %s" % (cnt, name, classes[name]["keywords"]))


if __name__ == "__main__":
    sys.exit(main())
