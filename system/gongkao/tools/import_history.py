# -*- coding: utf-8 -*-
"""
导入「近 N 年国考职位表 + 进面分数线」→ data/gongkao/import/history_scores.jsonl

为什么单独一个 importer：
  2027 当年的官方职位表**没有**进面分数线，`match_positions.py` 只能拿「招录人数 + 进面比例」
  当机会代理。要真正估「上岸概率」，必须把往年同一岗位 / 同口径岗位的**实际进面最低分**接进来。

三个年度文件（粉笔整理版）结构各不相同，所以**一律按表头名解析，不硬编码列号**：
  2024  sheet=职位表        31 列，有 职位属性/职位分布
  2025  sheet=首批+调剂     28 列，无 职位属性/职位分布
  2026  sheet=首批+调剂     30 列
  2025/2026 另有 sheet=补录，列序又不一样

用法：
    python tools/import_history.py                    # 用下方默认目录
    python tools/import_history.py <目录>             # 指定目录（里面有 3 个年度文件）
"""
import io
import json
import os
import re
import sys
from collections import Counter

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
IMPORT_DIR = os.path.join(ROOT, "data", "gongkao", "import")
OUT_PATH = os.path.join(IMPORT_DIR, "history_scores.jsonl")
STATS_PATH = os.path.join(IMPORT_DIR, "history_stats.json")

DEFAULT_DIR = r"D:\Cdata\Desktop\近3年国考职位表+进面分数线汇总"

# 表头别名 → 标准字段。按「包含」匹配，先长后短，避免「职位代码」误配「部门代码」。
ALIASES = [
    ("分数_首批", ["首批入面最低进面分数", "首批入面最低进面分", "首批进入面试最低分数",
                   "首批入面分数", "最低进面分数"]),
    ("分数_调剂", ["调剂进入面试最低分数", "调剂入面最低进面分", "调剂入面最低进面分数",
                   "调剂进入面试最低分"]),
    ("分数_补录", ["补录进入面试最低分数", "补录入面最低进面分", "补录入面最低进面分数"]),
    ("dept_name", ["部门名称"]),
    ("dept_code", ["部门代码"]),
    ("agency", ["用人司局"]),
    ("org_type", ["机构性质"]),
    ("position_name", ["招考职位"]),
    ("position_attr", ["职位属性"]),
    ("position_dist", ["职位分布"]),
    ("position_desc", ["职位简介"]),
    ("job_code", ["职位代码"]),
    ("org_level", ["机构层级"]),
    ("exam_category", ["考试类别"]),
    ("headcount", ["招考人数"]),
    ("major", ["专业"]),
    ("education", ["学历"]),
    ("degree", ["学位"]),
    ("political", ["政治面貌"]),
    ("grassroots_years", ["基层工作最低年限"]),
    ("service_project", ["服务基层项目工作经历"]),
    ("prof_test", ["是否在面试阶段组织专业能力测试"]),
    ("interview_ratio", ["面试人员比例"]),
    ("work_city", ["工作地点"]),
    ("hukou_city", ["落户地点"]),
    ("remark", ["备注"]),
]

FIELDS = ["dept_code", "dept_name", "agency", "org_type", "position_name", "position_attr",
          "position_dist", "position_desc", "job_code", "org_level", "exam_category",
          "headcount", "major", "education", "degree", "political", "grassroots_years",
          "service_project", "prof_test", "interview_ratio", "work_city", "hukou_city", "remark"]


def _s(v):
    if v is None:
        return ""
    if isinstance(v, float) and v == int(v):
        v = int(v)
    return str(v).strip()


def _num(v):
    """进面分 → float；'-' / '——' / '' 一律 None（表示当年无此渠道，不是 0 分）。"""
    t = _s(v)
    if not t or t in ("-", "——", "—", "/", "无"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def map_header(header):
    """表头行 → {标准字段: 列索引}。

    两轮匹配，**先精确后包含** —— 否则「部门代码+职位代码」这个复合列会
    抢走「部门代码」（包含匹配先命中索引 0），dept_code 变成 18 位复合串，
    跨年关联全断（实测命中率 0%）。这个顺序不能反。
    """
    cells = [_s(c) for c in header]
    used, out = set(), {}
    # 第一轮：完全相等
    for idx, h in enumerate(cells):
        if not h or idx in used:
            continue
        for field, keys in ALIASES:
            if field in out:
                continue
            if h in keys:
                out[field] = idx
                used.add(idx)
                break
    # 第二轮：包含（跳过复合列）
    for idx, h in enumerate(cells):
        if not h or idx in used or "+" in h:
            continue
        for field, keys in ALIASES:
            if field in out:
                continue
            for k in keys:
                if k in h:
                    out[field] = idx
                    used.add(idx)
                    break
            if idx in used:
                break
    return out


def iter_rows(path):
    """按魔数判断真实格式（这批文件扩展名不可信）。yield (sheet_name, header, rows)。"""
    with open(path, "rb") as f:
        magic = f.read(4)
    if magic == b"PK\x03\x04":
        import openpyxl
        with open(path, "rb") as f:
            buf = io.BytesIO(f.read())
        wb = openpyxl.load_workbook(buf, read_only=True, data_only=True)
        try:
            for ws in wb.worksheets:
                rows = ws.iter_rows(values_only=True)
                first = next(rows, None)
                if first is None:
                    continue
                first = [_s(c) for c in first]
                # 第 1 行是大标题，第 2 行才是表头；表头里得有「部门名称」才算数
                if any("部门名称" in c for c in first):
                    yield ws.title, first, rows
                else:
                    second = next(rows, None)
                    if second is None:
                        continue
                    second = [_s(c) for c in second]
                    if any("部门名称" in c for c in second):
                        yield ws.title, second, rows
        finally:
            wb.close()
    else:
        import xlrd
        bk = xlrd.open_workbook(path)
        for sh in (bk.sheet_by_name(n) for n in bk.sheet_names()):
            if not sh.nrows:
                continue
            r0 = [_s(sh.cell_value(0, c)) for c in range(sh.ncols)]
            if any("部门名称" in c for c in r0):
                hdr_r, header = 1, r0
            else:
                if sh.nrows < 2:
                    continue
                hdr_r = 2
                header = [_s(sh.cell_value(1, c)) for c in range(sh.ncols)]
            rows = ([sh.cell_value(r, c) for c in range(sh.ncols)] for r in range(hdr_r, sh.nrows))
            yield sh.name, header, rows


def detect_exam_id(fname):
    m = re.search(r"(20\d{2})", fname)
    return ("%s国考" % m.group(1)) if m else "未知年度"


def main():
    src_dir = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DIR
    files = sorted(f for f in os.listdir(src_dir) if f.lower().endswith((".xls", ".xlsx")))
    if not files:
        print("!! 目录里没有 xls/xlsx: %s" % src_dir)
        return 1

    records, per_file, score_hist = [], [], Counter()
    for fn in files:
        path = os.path.join(src_dir, fn)
        exam_id = detect_exam_id(fn)
        n_before = len(records)
        sheet_info = []
        for sheet, header, rows in iter_rows(path):
            cmap = map_header(header)
            if "dept_name" not in cmap or "job_code" not in cmap:
                sheet_info.append({"sheet": sheet, "skipped": "表头缺少 部门名称/职位代码"})
                continue
            got = {"score": 0, "rows": 0}
            for raw in rows:
                rec = {}
                for f in FIELDS:
                    i = cmap.get(f)
                    rec[f] = _s(raw[i]) if i is not None and i < len(raw) else ""
                if not rec["dept_name"] and not rec["job_code"]:
                    continue
                sc = {k: _num(raw[cmap[k]]) for k in ("分数_首批", "分数_调剂", "分数_补录")
                      if k in cmap}
                # 每个 sheet 只取「一个」有效分数列：补录 sheet 里只有补录分
                first = sc.get("分数_首批") or sc.get("分数_调剂") or sc.get("分数_补录")
                if first is None:
                    continue
                rec["score_first"] = sc.get("分数_首批")
                rec["score_adjust"] = sc.get("分数_调剂")
                rec["score_supplement"] = sc.get("分数_补录")
                rec["exam_id"] = exam_id
                rec["sheet"] = sheet
                rec["hid"] = "%s|%s|%s" % (exam_id, rec["dept_code"], rec["job_code"])
                rec["source_file"] = fn
                records.append(rec)
                got["score"] += 1
                score_hist[exam_id] += 1
            got["rows"] = len(records) - n_before
            sheet_info.append({"sheet": sheet, "with_score": got["score"],
                               "cols_mapped": len(cmap)})
        per_file.append({"file": fn, "exam_id": exam_id,
                         "records": len(records) - n_before, "sheets": sheet_info})

    os.makedirs(IMPORT_DIR, exist_ok=True)
    tmp = OUT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, OUT_PATH)

    # 按年度 × 城市的样本量，供前端判断「这个城市的分数样本够不够」
    city_year = Counter((r["exam_id"], r["work_city"]) for r in records)
    stats = {
        "source_dir": src_dir,
        "total": len(records),
        "by_exam": dict(score_hist),
        "files": per_file,
        "city_year_top": [{"exam_id": k[0], "city": k[1], "n": v}
                          for k, v in city_year.most_common(60)],
        "score_range": {
            "min": min((r["score_first"] for r in records if r["score_first"]), default=None),
            "max": max((r["score_first"] for r in records if r["score_first"]), default=None),
        },
    }
    with open(STATS_PATH, "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)

    print("导入完成：%d 条历史岗位（带进面分）→ %s" % (len(records), OUT_PATH))
    for pf in per_file:
        print("  %s  [%s]  %d 条" % (pf["file"], pf["exam_id"], pf["records"]))
        for si in pf["sheets"]:
            if "skipped" in si:
                print("    - %-18s 跳过：%s" % (si["sheet"], si["skipped"]))
            else:
                print("    - %-18s 映射 %d 列，带分 %d 条" % (
                    si["sheet"], si["cols_mapped"], si["with_score"]))
    print("  分数区间：%s ~ %s" % (stats["score_range"]["min"], stats["score_range"]["max"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
