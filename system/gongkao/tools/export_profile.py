# -*- coding: utf-8 -*-
"""
按真实画像筛选岗位并导出表格（xlsx / csv）。

复用 match_positions 的过滤与打分逻辑（唯一源），在其之上补三件事：
  1) 「意向省市 ∪ 编制在京但外地办公」的归类（用户的 OR 条件）
  2) 从**备注**里解析出表面列看不到的隐性硬条件：
     限应届 / 性别限制 / 最低服务年限 / 英语要求 / 体测体检 / 党员 / 工作经历
     —— 这些岗位表结构列里没有，却真实一票否决，必须显式列出而不是静默过滤。
  3) 输出带表头冻结 + 自动筛选的 .xlsx（供 Excel/WPS 直接打开）。

⚠️ 隐性条件只做「提示」，不做「硬淘汰」：口径因单位而异，交给人判断。
   （例如「非应届毕业生应为具有2年以上工作经历的国有企事业单位在职人员」
     并非单纯限应届，机械过滤会误伤。）

用法：
    python tools/export_profile.py [画像json] [--all] [--csv-only]
      画像json 默认 data/gongkao/import/profile.real.json
      --all     只按硬条件过滤，不限制意向省市/异地办公（导出全量可报）
      --csv-only 不生成 xlsx，只出 csv
"""
import csv
import datetime
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import match_positions as M  # noqa: E402

ROOT = M.ROOT
IMPORT_DIR = M.IMPORT_DIR
EXPORT_DIR = os.path.join(ROOT, "data", "gongkao", "export")

# 中央「本级」类机构：编制在京，但办公地可能在外地（专利审查协作中心、
# 审计署特派办、统计局调查总队、气象局、银保监/证监派出机构…）。
# 与之相对，「中央国家行政机关省级以下直属机构」编制在外地，不算。
CENTRAL_ORG_TYPES = {
    "中央党群机关",
    "群团机关",
    "中央国家行政机关（本级）",
    "中央党群机关参照公务员法管理事业单位",
    "中央国家行政机关参照公务员法管理事业单位",
}

CN_DIGIT = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
            "七": 7, "八": 8, "九": 9, "十": 10}


# ── 备注解析 ────────────────────────────────────────────────────────────
def _to_int(s):
    if s is None:
        return None
    s = str(s).strip()
    if s.isdigit():
        return int(s)
    if s in CN_DIGIT:
        return CN_DIGIT[s]
    if len(s) == 2 and s[0] == "十":          # 十五 → 15
        return 10 + CN_DIGIT.get(s[1], 0)
    if len(s) == 3 and s[0] == "二" and s[1] == "十":  # 二十五 → 25
        return 20 + CN_DIGIT.get(s[2], 0)
    return None


RE_SERVICE_YEARS = re.compile(
    r"(?:最低服务年限|最低服务期|服务年限|服务期)[^0-9一二三四五六七八九十]{0,6}"
    r"([0-9]{1,2}|[一二三四五六七八九十]{1,3})\s*年")


def parse_remark(rm):
    """备注 → 隐性条件 dict。无法确定的一律留空，不臆测。"""
    r = (rm or "").replace(" ", "")
    out = {"应届要求": "", "性别限制": "", "最低服务年限": "",
           "英语要求": "", "体测体检": "", "党员要求": "", "工作经历要求": ""}

    # 应届（含「2027届高校毕业生」「限应届」等惯用写法）
    # 注意「非应届毕业生应为具有2年以上工作经历…」是**允许**非应届，不能判成限应届，
    # 所以先判显式限制词，再判「非应届」。
    # 2026-10 修两个实测 bug：
    #   ① 漏判裸写的「应届高校毕业生，本单位不提供宿舍」（2027 税务系统大量这么写，不带年份也不带「限」）
    #   ② 误判「非应届毕业生报考，应具有2年以上…」（"非应届毕业生报考" 里含子串 "应届毕业生报考"）
    hard_limit = (
        re.search(r"(仅限|限|只招|面向)\s*(20\d{2}届)?\s*应届", r)
        or re.search(r"20\d{2}届(高校)?毕业生", r)
        or re.search(r"(?<!非)应届毕业生报考", r)
        or re.search(r"(^|[，,；;。])\s*应届高校毕业生", r)
    )
    if hard_limit:
        out["应届要求"] = "限应届"
    elif "非应届" in r:
        out["应届要求"] = "非应届需条件"
    elif "应届" in r:
        out["应届要求"] = "提及应届"

    # 性别
    if re.search(r"(仅限|限)(男|男性)", r):
        out["性别限制"] = "限男"
    elif re.search(r"(仅限|限)(女|女性)", r):
        out["性别限制"] = "限女"
    elif "男性" in r and re.search(r"(适合|建议|适宜)", r):
        out["性别限制"] = "建议男"
    elif "女性" in r and re.search(r"(适合|建议|适宜)", r):
        out["性别限制"] = "建议女"
    elif "男性" in r:
        out["性别限制"] = "提及男"
    elif "女性" in r:
        out["性别限制"] = "提及女"

    # 最低服务年限
    m = RE_SERVICE_YEARS.search(r)
    if m:
        n = _to_int(m.group(1))
        if n:
            out["最低服务年限"] = "%d年" % n

    # 英语
    if re.search(r"(英语|CET|雅思|托福|专四|专八)", r, re.I):
        if re.search(r"(四级|六级|CET-?[46]|专四|专八|雅思|托福|英语)", r, re.I):
            out["英语要求"] = "是"

    # 体测 / 特殊体检
    if re.search(r"(体能测评|体测|心理素质测评|人民警察|公安机关)", r):
        out["体测体检"] = "是"

    # 党员
    if "中共党员" in r or "党员" in r:
        out["党员要求"] = "是"

    # 工作经历
    if re.search(r"(工作经历|工作年限|从业经历)", r):
        out["工作经历要求"] = "是"

    return out


# ── 归类 ────────────────────────────────────────────────────────────────
def classify(job, p):
    """返回 (归类标签, 是否编制在京异地办公)。"""
    wc = job.get("work_city", "")
    in_intent = False
    for c in p.get("preferred_cities", []):
        if c and c in wc:
            in_intent = True
            break
    if not in_intent:
        for prov in p.get("preferred_provinces", []):
            if prov and prov in wc:
                in_intent = True
                break
    beijing_remote = job.get("org_type") in CENTRAL_ORG_TYPES and "北京" not in wc
    if in_intent and beijing_remote:
        tag = "意向城市+编制在京异地"
    elif in_intent:
        tag = "意向省市"
    elif beijing_remote:
        tag = "编制在京异地办公"
    else:
        tag = "其他"
    return tag, beijing_remote


# ── 输出列 ──────────────────────────────────────────────────────────────
HEADERS = [
    "序号", "归类", "非应届可报", "匹配层级", "匹配依据", "总分",
    "招录机关", "用人司局", "职位名称", "职位代码", "机构性质", "机构层级",
    "招录人数", "工作地点", "落户地点", "编制在京异地办公",
    "学历要求", "学位要求", "政治面貌", "基层工作年限", "基层项目",
    "加试专业能力测试", "面试比例",
    "限应届", "性别限制", "最低服务年限", "英语要求", "体测/特殊体检", "党员要求", "工作经历要求",
    "专业要求", "考试类别", "职位属性", "职位分布", "职位简介", "备注", "咨询电话",
]


def _flat(s):
    """单元格内换行会破坏 CSV 观感，统一压成单行。"""
    return re.sub(r"\s*[\r\n]+\s*", " ", str(s or "")).strip()


def fresh_ok(rk, p):
    """以「非应届」身份判断应届维度是否可报。返回 (标签, 排序权重)。"""
    if p.get("fresh_graduate", False):
        return "（应届）可报", 0
    xr = rk["应届要求"]
    if xr == "限应届":
        return "否（限应届）", 2
    if xr == "非应届需条件":
        return "需条件（国有企事业2年经历）", 1
    return "是", 0


def build_row(idx, job, p, level, why, total):
    tag, bj = classify(job, p)
    rk = parse_remark(job.get("remark", ""))
    return [
        idx, tag, fresh_ok(rk, p)[0], level, why, total,
        job.get("dept_name", ""), job.get("agency", ""), job.get("position_name", ""),
        job.get("job_code", ""), job.get("org_type", ""), job.get("org_level", ""),
        job.get("headcount", ""), job.get("work_city", ""), job.get("hukou_city", ""),
        "是" if bj else "",
        job.get("education", ""), job.get("degree", ""), job.get("political", ""),
        job.get("grassroots_years", ""), job.get("service_project", ""),
        job.get("prof_test", ""), job.get("interview_ratio", ""),
        rk["应届要求"], rk["性别限制"], rk["最低服务年限"], rk["英语要求"],
        rk["体测体检"], rk["党员要求"], rk["工作经历要求"],
        _flat(job.get("major", "")), _flat(job.get("exam_category", "")), _flat(job.get("position_attr", "")),
        _flat(job.get("position_dist", "")), _flat(job.get("position_desc", "")),
        _flat(job.get("remark", "")), _flat(job.get("phone1", "")),
    ]


# ── 主流程 ──────────────────────────────────────────────────────────────
def collect(profile, jobs=None, restrict_intent=True):
    """硬过滤 + 归类筛选 + 打分。返回 dict(p, rows_all, ...)。"""
    p = M.normalize_profile(profile)
    jobs = jobs if jobs is not None else M.load_jobs()
    res = M.run(p, jobs, topn=10 ** 9)          # topn 足够大 = 全量
    top = res["top"]                            # 已按总分降序，含 match_level/why
    if restrict_intent:
        keep = []
        for j in top:
            tag, _ = classify(j, p)
            if tag != "其他":
                keep.append(j)
        top = keep
    return p, res, top


def write_csv(path, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADERS)
        w.writerows(rows)


def write_xlsx(path, rows, p, res, tag_stat, restrict_intent, elig_stat=None):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "岗位清单"

    head_fill = PatternFill("solid", fgColor="2F6FED")
    head_font = Font(color="FFFFFF", bold=True, size=10)
    warn_font = Font(color="C0392B", size=10)     # 隐性硬条件命中 → 红字
    warn_fill = PatternFill("solid", fgColor="FDECEA")
    ok_fill = PatternFill("solid", fgColor="F3F6FB")

    ws.append(HEADERS)
    for c in ws[1]:
        c.fill = head_fill
        c.font = head_font
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    warn_col_ids = {HEADERS.index(x) + 1 for x in
                    ("限应届", "性别限制", "最低服务年限", "英语要求", "体测/特殊体检")}

    for r in rows:
        ws.append(r)
    for row in ws.iter_rows(min_row=2, max_row=ws.max_row, max_col=len(HEADERS)):
        for c in row:
            c.alignment = Alignment(vertical="top", wrap_text=False)
            if c.column in warn_col_ids and c.value:
                c.font = warn_font
                c.fill = warn_fill
            row[0].alignment = Alignment(horizontal="center", vertical="top")

    widths = {"序号": 5, "归类": 16, "非应届可报": 20, "匹配层级": 9, "匹配依据": 30, "总分": 6,
              "招录机关": 16, "用人司局": 16, "职位名称": 30, "职位代码": 13,
              "机构性质": 22, "机构层级": 8, "招录人数": 7, "工作地点": 14,
              "落户地点": 14, "编制在京异地办公": 9, "学历要求": 12, "学位要求": 12,
              "政治面貌": 14, "基层工作年限": 9, "基层项目": 12, "加试专业能力测试": 9,
              "面试比例": 8, "限应届": 14, "性别限制": 9, "最低服务年限": 10,
              "英语要求": 8, "体测/特殊体检": 10, "党员要求": 8, "工作经历要求": 9,
              "专业要求": 40, "考试类别": 18, "职位属性": 14, "职位分布": 12,
              "职位简介": 30, "备注": 60, "咨询电话": 14}
    for i, h in enumerate(HEADERS, 1):
        ws.column_dimensions[get_column_letter(i)].width = widths.get(h, 12)
    ws.freeze_panes = "D2"
    ws.auto_filter.ref = "A1:%s%d" % (get_column_letter(len(HEADERS)), ws.max_row)

    # ---- 说明页 ----
    ws2 = wb.create_sheet("筛选说明")
    ws2.column_dimensions["A"].width = 22
    ws2.column_dimensions["B"].width = 90
    title_font = Font(bold=True, size=11)
    info = [
        ("画像", p.get("name", "")),
        ("学历/学位", "%s / %s" % (p.get("education"), p.get("degree"))),
        ("专业", "、".join(p.get("major_names", []))),
        ("政治面貌", p.get("political", "")),
        ("基层工作年限", "%s 年" % p.get("grassroots_years", 0)),
        ("意向省市", "、".join(p.get("preferred_cities", []) or p.get("preferred_provinces", []))),
        ("补充条件", "编制在京但外地办公（中央本级类机构 ∩ 工作地非京）"),
        ("—" * 10, "—" * 20),
        ("岗位池", "%d 个（%s）" % (res["pool"]["total"], res["pool"]["exam_id"])),
        ("最终可报(硬条件)", "%d 个" % res["candidate_count"]),
        ("本次导出", "%d 条%s" % (len(rows), "" if restrict_intent else "（未限意向）")),
        ("—" * 10, "—" * 20),
    ]
    for row in res["funnel"]:
        info.append(("漏斗·" + row["step"], "%d" % row["count"]))
    ok = ("exact", "derived", "catalog")
    for row in res["levels"]:
        info.append(("专业匹配层·" + row["label"], "%d (%.1f%%)" % (row["count"], row["pct"])))
    for row in res["reasons"]:
        info.append(("淘汰·" + row["reason"], "%d" % row["count"]))
    info.append(("—" * 10, "—" * 20))
    for k, v in sorted(tag_stat.items(), key=lambda x: -x[1]):
        info.append(("归类·" + k, "%d" % v))
    if elig_stat:
        for k in ("可报", "需条件", "不可报"):
            if k in elig_stat:
                info.append(("非应届可报·" + k, "%d" % elig_stat[k]))
    info.append(("—" * 10, "—" * 20))
    info.append(("说明1", "隐性条件（限应届/性别/最低服务年限/英语/体测）从「备注」解析，仅提示不淘汰，红色底为命中，请结合备注原文判断。"))
    info.append(("说明2", "本表无往年报名人数与进面分数线，「总分」由 城市35/机会30/学历20/属性15 加权得出，不是上岸概率。"))
    for i, (k, v) in enumerate(info, 1):
        ws2.cell(i, 1, k).font = title_font
        ws2.cell(i, 2, v).alignment = Alignment(wrap_text=True, vertical="top")
    wb.save(path)


def main():
    args = sys.argv[1:]
    csv_only = "--csv-only" in args
    restrict_intent = "--all" not in args
    args = [a for a in args if not a.startswith("--")]
    prof_path = args[0] if args else os.path.join(IMPORT_DIR, "profile.real.json")
    raw = json.load(open(prof_path, encoding="utf-8"))

    p, res, top = collect(raw, restrict_intent=restrict_intent)
    # 把「非应届可报」的岗位顶到前面（组内仍按总分降序），避免 65% 的限应届岗霸屏。
    top.sort(key=lambda j: (fresh_ok(parse_remark(j.get("remark", "")), p)[1], -j["total"]))
    rows, tag_stat, elig_stat = [], {}, {}
    for i, j in enumerate(top, 1):
        tag, _ = classify(j, p)
        tag_stat[tag] = tag_stat.get(tag, 0) + 1
        eb = fresh_ok(parse_remark(j.get("remark", "")), p)[0]
        key = "可报" if eb in ("是", "（应届）可报") else ("需条件" if "需条件" in eb else "不可报")
        elig_stat[key] = elig_stat.get(key, 0) + 1
        rows.append(build_row(i, j, p, j.get("match_level", ""), j.get("match_why", ""), j["total"]))

    os.makedirs(EXPORT_DIR, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M")
    safe = re.sub(r"[^\w\u4e00-\u9fa5]+", "_", p.get("name", "画像"))[:30]
    base = os.path.join(EXPORT_DIR, "公考选岗_%s_%s" % (safe, stamp))

    print("=" * 78)
    print("画像：%s" % p.get("name"))
    print("  学历 %s / 学位 %s / 政治 %s / 基层 %s 年 / 专业 %s" % (
        p["education"], p["degree"], p["political"], p["grassroots_years"],
        "、".join(p["major_names"])))
    print("岗位池 %d ｜ 硬条件后 %d ｜ 本次导出 %d" % (
        res["pool"]["total"], res["candidate_count"], len(rows)))
    print("归类：", " ｜ ".join("%s %d" % (k, v) for k, v in
                              sorted(tag_stat.items(), key=lambda x: -x[1])))
    print("非应届可报：", " ｜ ".join("%s %d" % (k, v) for k, v in
                                sorted(elig_stat.items(), key=lambda x: -x[1])))
    print("=" * 78)

    csv_path = base + ".csv"
    write_csv(csv_path, rows)
    print("CSV →", csv_path)
    if not csv_only:
        try:
            xlsx_path = base + ".xlsx"
            write_xlsx(xlsx_path, rows, p, res, tag_stat, restrict_intent, elig_stat)
            print("XLSX →", xlsx_path)
        except ImportError as e:
            print("(未安装 openpyxl，跳过 xlsx：%s)" % e)

    # 命令行预览前 15 条
    print("\n%-4s %-5s %-16s %-22s %-14s %s" % ("#", "分", "非应届可报", "招录机关", "工作地点", "隐性条件"))
    for r in rows[:15]:
        w = [x for x in (r[23], r[24], r[25], r[26], r[27]) if x]
        print("%-4s %-5s %-16s %-22s %-14s %s" % (
            r[0], r[5], r[2], str(r[6])[:20], str(r[13])[:12], "/".join(w) or "-"))


if __name__ == "__main__":
    main()
