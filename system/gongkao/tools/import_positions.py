# -*- coding: utf-8 -*-
"""
2027 国考职位表导入（原型）。

把招考简章 .xls 的 4 张业务表统一解析为结构化岗位记录，落盘为
positions.jsonl / positions.csv / schema.json / stats.json，并输出数据质量统计。

真实结构（已实测）：
  - 5 个 sheet：4 张业务表 + 1 张隐藏空表 Sheet1
  - 每张业务表 r0 = 免责横幅，r1 = 表头，r2 起为数据
  - 岗位唯一键 = 部门代码 + 职位代码（职位代码单独不唯一）

用法：
    python tools/import_positions.py [源文件路径]
"""
import csv
import json
import os
import sys
from collections import Counter, OrderedDict

import xlrd

EXAM_ID = "2027国考"

# 列名 -> 英文键（与需求文档 7.4 的 jobs 表字段对齐）
COLMAP = OrderedDict([
    ("部门代码", "dept_code"),
    ("部门名称", "dept_name"),
    ("用人司局", "agency"),
    ("机构性质", "org_type"),
    ("招考职位", "position_name"),
    ("职位属性", "position_attr"),
    ("职位分布", "position_dist"),
    ("职位简介", "position_desc"),
    ("职位代码", "job_code"),
    ("机构层级", "org_level"),
    ("考试类别", "exam_category"),
    ("招考人数", "headcount"),
    ("专业", "major"),
    ("学历", "education"),
    ("学位", "degree"),
    ("政治面貌", "political"),
    ("基层工作最低年限", "grassroots_years"),
    ("服务基层项目工作经历", "service_project"),
    ("是否在面试阶段组织专业能力测试", "prof_test"),
    ("面试人员比例", "interview_ratio"),
    ("工作地点", "work_city"),
    ("落户地点", "hukou_city"),
    ("备注", "remark"),
    ("部门网站", "dept_website"),
    ("咨询电话1", "phone1"),
    ("咨询电话2", "phone2"),
    ("咨询电话3", "phone3"),
])

FIELDS = ["uid", "exam_id", "sheet"] + list(COLMAP.values())

# 需要看取值分布的关键列（枚举型）
ENUM_COLS = ["education", "degree", "political", "grassroots_years", "service_project",
             "position_attr", "position_dist", "org_level", "exam_category",
             "interview_ratio", "prof_test"]


def s(v):
    """单元格值 -> 干净字符串；float 整数还原为 '1' 而不是 '1.0'。"""
    if v is None:
        return ""
    if isinstance(v, float):
        return str(int(v)) if v == int(v) else repr(v)
    return str(v).strip()


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else \
        r"D:\Cdata\Desktop\中央机关及其直属机构2027年度考试录用公务员招考简章(1).xls"
    root = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
    outdir = os.path.join(root, "data", "gongkao", "import")
    os.makedirs(outdir, exist_ok=True)

    bk = xlrd.open_workbook(src)
    rows = []
    sheets_info = []
    blank_skipped = 0

    for name in bk.sheet_names():
        sh = bk.sheet_by_name(name)
        if getattr(sh, "visibility", 0) != 0 or sh.nrows < 3:
            continue
        header = [s(sh.cell_value(1, c)) for c in range(sh.ncols)]
        missing = [h for h in COLMAP if h not in header]
        idx = {h: header.index(h) for h in COLMAP if h in header}
        n_ok = 0
        for r in range(2, sh.nrows):
            rec, empty = {}, True
            for cn, en in COLMAP.items():
                if cn not in idx:
                    rec[en] = ""
                    continue
                v = s(sh.cell_value(r, idx[cn]))
                if v:
                    empty = False
                rec[en] = v
            if empty:
                blank_skipped += 1
                continue
            rec["uid"] = rec["dept_code"] + "|" + rec["job_code"]
            rec["exam_id"] = EXAM_ID
            rec["sheet"] = name
            rows.append(rec)
            n_ok += 1
        sheets_info.append({"name": name, "rows_total": sh.nrows, "rows_data": n_ok,
                            "header_missing": missing})

    # ---- 落盘 ----
    with open(os.path.join(outdir, "positions.jsonl"), "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    with open(os.path.join(outdir, "positions.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    # ---- 统计 ----
    uid_counter = Counter(r["uid"] for r in rows)
    dup_uids = [k for k, v in uid_counter.items() if v > 1]

    missing_rate = {}
    for en in COLMAP.values():
        n = sum(1 for r in rows if not str(r.get(en, "")).strip())
        missing_rate[en] = {"missing": n, "rate": round(n / len(rows) * 100, 2) if rows else 0}

    enums = {}
    for en in ENUM_COLS:
        c = Counter(r.get(en, "") for r in rows)
        enums[en] = {"distinct": len(c), "top": c.most_common(25)}

    majors = Counter(r.get("major", "") for r in rows)

    stats = {
        "source_file": os.path.basename(src),
        "exam_id": EXAM_ID,
        "total_rows": len(rows),
        "blank_rows_skipped": blank_skipped,
        "sheets": sheets_info,
        "unique_uid": len(uid_counter),
        "duplicate_uid_count": len(dup_uids),
        "duplicate_uid_samples": dup_uids[:5],
        "headcount_total": sum(int(r["headcount"]) for r in rows if str(r["headcount"]).isdigit()),
        "missing_rate": missing_rate,
        "enums": enums,
        "major_distinct": len(majors),
        "major_top": majors.most_common(10),
    }
    with open(os.path.join(outdir, "stats.json"), "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)

    with open(os.path.join(outdir, "schema.json"), "w", encoding="utf-8") as f:
        json.dump({"exam_id": EXAM_ID, "column_map": COLMAP, "fields": FIELDS,
                   "key": "dept_code + job_code", "header_row": 1, "data_start_row": 2,
                   "notes": "r0 为免责横幅需跳过；隐藏空表 Sheet1 忽略"}, f,
                  ensure_ascii=False, indent=2)

    # ---- 控制台摘要 ----
    print("源文件      :", stats["source_file"])
    print("导出目录    :", outdir)
    print("岗位记录数  :", stats["total_rows"], "（跳过空行", blank_skipped, "）")
    print("招录总人数  :", stats["headcount_total"])
    print("唯一 uid    :", stats["unique_uid"], " 重复 uid:", stats["duplicate_uid_count"])
    for si in sheets_info:
        print("  - %-32s 数据 %5d 行  缺失列:%s" % (si["name"], si["rows_data"], si["header_missing"] or "无"))
    print("\n关键列取值分布：")
    for en, d in enums.items():
        top = "，".join("%s×%d" % (k or "(空)", v) for k, v in d["top"][:8])
        print("  %-18s 共%3d种 | %s" % (en, d["distinct"], top))
    print("\n专业列：共 %d 个不同取值（前 5：%s）" % (
        stats["major_distinct"], "；".join("%s×%d" % (k[:24], v) for k, v in stats["major_top"][:5])))
    print("\n缺失率 > 0 的列：")
    for en, d in sorted(missing_rate.items(), key=lambda kv: -kv[1]["rate"]):
        if d["missing"]:
            print("  %-18s %6d  %5.2f%%" % (en, d["missing"], d["rate"]))
    print("\n产物：positions.jsonl / positions.csv / stats.json / schema.json")


if __name__ == "__main__":
    main()
