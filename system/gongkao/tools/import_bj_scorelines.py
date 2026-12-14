#!/usr/bin/env python3
"""导入「北京市考官方笔试合格分数线」→ data/gongkao/study/bj_scorelines.json

【为什么要这个】
职位表能给「招几个人」，历史分数线库只覆盖国考（import_history.py）。
省考这一侧，官方唯一公开的、有据可查的分数口径就是**分层合格线**——
它决定你「有没有资格进面试名单」，不是各岗位的实际进面分（那个官方从不公布）。

所以本文件只放两类官方事实：
  1. 各年度「笔试合格分数线」分层数值（市级 / 区级 / 乡镇街道基层 / 艰苦边远）
  2. 特殊群体职位（服务基层项目人员、退役大学生士兵、残疾人、选调生、公安）的单独划线
每条都带公告标题 + 链接 + 公布日期，页面上要能点回原文。

【数据来历】
2018–2026 逐年在北京市公务员局公告里核对过；2024/2025/2026 三年是官网原文页，
其余年度为官方公告的转载页（数值与相邻年度一致，公告措辞有调整，已在 note 里写明）。

用法：
  python tools/import_bj_scorelines.py          # 生成 / 覆盖 json
  python tools/import_bj_scorelines.py --check  # 只校验不写盘
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

STUDY_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(HERE))), "data", "gongkao", "study")
OUT_PATH = os.path.join(STUDY_DIR, "bj_scorelines.json")

REGION = "北京"
EXAM = "北京市各级机关考试录用公务员（市考 / 京考）"

TIERS = [
    {"key": "city", "label": "市级机关"},
    {"key": "district", "label": "区级机关"},
    {"key": "town", "label": "乡镇街道基层"},
    {"key": "remote", "label": "艰苦边远地区乡镇街道"},
]

# 各年度官方口径。normal = 普通职位 [行测下限, 总分下限]
# special = 特殊群体单独划线（label 用当年公告原话，不同年份措辞不一样）
YEARS = [
    {
        "year": 2026, "announced": "2026-01-05", "source_kind": "official",
        "source_title": "北京市各级机关2026年度考试录用公务员笔试合格分数线",
        "source_url": "https://www.beijing.gov.cn/gongkai/rsxx/gwyzk/202601/t20260105_4400092.html",
        "normal": {"city": [60, 110], "district": [60, 105], "town": [60, 100], "remote": [55, 95]},
        "special": [
            {"label": "服务基层项目人员 / 退役大学生士兵 · 市级", "xingce": 60, "total": 105},
            {"label": "服务基层项目人员 / 退役大学生士兵 · 区级", "xingce": 60, "total": 100},
            {"label": "服务基层项目人员 / 退役大学生士兵 · 乡镇街道及艰苦边远", "xingce": 55, "total": 95},
            {"label": "残疾人职位 / 特殊职位", "xingce": 55, "total": 95},
        ],
        "extra": ["公安机关人民警察职位：按所属层级划线，且专业科目考试满 45 分"],
        "note": "2026 与 2024、2025 三个年度四档数值完全一致。",
    },
    {
        "year": 2025, "announced": "2025-01-08", "source_kind": "official",
        "source_title": "北京市各级机关2025年度考试录用公务员笔试合格分数线",
        "source_url": "https://www.bjdj.gov.cn/article/3000200588.html",
        "normal": {"city": [60, 110], "district": [60, 105], "town": [60, 100], "remote": [55, 95]},
        "special": [
            {"label": "服务基层项目人员 / 退役大学生士兵 · 市级", "xingce": 60, "total": 105},
            {"label": "服务基层项目人员 / 退役大学生士兵 · 区级", "xingce": 60, "total": 100},
            {"label": "服务基层项目人员 / 退役大学生士兵 · 乡镇街道及艰苦边远", "xingce": 55, "total": 95},
            {"label": "残疾人职位 / 特殊职位", "xingce": 55, "total": 95},
        ],
        "extra": ["公安机关人民警察职位：按所属层级划线，且专业科目考试满 45 分"],
        "note": "",
    },
    {
        "year": 2024, "announced": "2024-01-05", "source_kind": "official",
        "source_title": "北京市各级机关2024年度考试录用公务员笔试合格分数线",
        "source_url": "https://www.beijing.gov.cn/gongkai/rsxx/gwyzk/202401/t20240105_3526886.html",
        "normal": {"city": [60, 110], "district": [60, 105], "town": [60, 100], "remote": [55, 95]},
        "special": [
            {"label": "服务基层项目人员 / 退役大学生士兵 · 市级", "xingce": 60, "total": 105},
            {"label": "服务基层项目人员 / 退役大学生士兵 · 区级", "xingce": 60, "total": 100},
            {"label": "服务基层项目人员 / 退役大学生士兵 · 乡镇街道及艰苦边远", "xingce": 55, "total": 95},
            {"label": "残疾人职位 / 特殊职位", "xingce": 55, "total": 95},
        ],
        "extra": ["公安机关人民警察职位：按所属层级划线，且专业科目考试满 45 分"],
        "note": "",
    },
    {
        "year": 2023, "announced": "2023-03-14", "source_kind": "reprint",
        "source_title": "北京市各级机关2023年度考试录用公务员笔试合格分数线（北京组工，转载页）",
        "source_url": "https://www.huatu.com/sdgk/2629261.html",
        "normal": {"city": [60, 110], "district": [60, 105], "town": [60, 100], "remote": [55, 95]},
        "special": [
            {"label": "退役大学生士兵 · 市级", "xingce": 60, "total": 105},
            {"label": "退役大学生士兵 · 区级", "xingce": 60, "total": 100},
            {"label": "退役大学生士兵 · 乡镇街道及艰苦边远", "xingce": 55, "total": 95},
            {"label": "面向残疾人职位 / 特殊职位", "xingce": 55, "total": 95},
        ],
        "extra": ["公安机关人民警察职位：按所属层级划线，且专业科目考试满 45 分"],
        "note": "该年度因疫情笔试推迟到 3 月，成绩 2023-03-14 公布；公告里只有「退役大学生士兵职位」，没有「服务基层项目人员」这一档。",
    },
    {
        "year": 2022, "announced": "2022-01-10", "source_kind": "reprint",
        "source_title": "北京市各级机关2022年度考试录用公务员笔试合格分数线（北京组工）",
        "source_url": "https://app.bjtitle.com/8816/newshow.php?newsid=6073186",
        "normal": {"city": [60, 110], "district": [60, 105], "town": [60, 100], "remote": [55, 95]},
        "special": [
            {"label": "退役大学生士兵 · 市级", "xingce": 60, "total": 105},
            {"label": "退役大学生士兵 · 区级", "xingce": 60, "total": 100},
            {"label": "退役大学生士兵 · 乡镇街道及艰苦边远", "xingce": 55, "total": 95},
            {"label": "面向残疾人职位 / 特殊职位", "xingce": 55, "total": 95},
        ],
        "extra": ["公安机关人民警察职位：按所属层级划线，且专业科目考试满 45 分"],
        "note": "",
    },
    {
        "year": 2021, "announced": "2021-01", "source_kind": "reprint",
        "source_title": "北京公务员考试近五年分数线（中公教育整理，2021 年度条目）",
        "source_url": "https://www.offcn.com/bjgwy/2022/0902/30269.html",
        "normal": {"city": [60, 110], "district": [60, 105], "town": [60, 100], "remote": [55, 95]},
        "special": [
            {"label": "退役大学生士兵 · 市级", "xingce": 60, "total": 105},
            {"label": "退役大学生士兵 · 区级", "xingce": 60, "total": 100},
            {"label": "退役大学生士兵 · 基层及艰苦边远", "xingce": 55, "total": 95},
            {"label": "面向残疾人职位 / 特殊职位", "xingce": 55, "total": 95},
        ],
        "extra": ["公安机关人民警察职位、行政执法类职位：按所属层级划线，且专业科目考试满 45 分"],
        "note": "该年度公告用词是「基层 / 艰苦边远地区基层」，不是「乡镇街道基层」；另有行政执法类职位单独提及。",
    },
    {
        "year": 2020, "announced": "2020-01", "source_kind": "reprint",
        "source_title": "北京公务员考试近五年分数线（中公教育整理，2020 年度条目）",
        "source_url": "https://www.offcn.com/bjgwy/2022/0902/30269.html",
        "normal": {"city": [60, 110], "district": [60, 105], "town": [60, 100], "remote": [55, 95]},
        "special": [
            {"label": "选调生职位", "xingce": 60, "total": 110},
            {"label": "退役大学生士兵 · 市级", "xingce": 60, "total": 105},
            {"label": "退役大学生士兵 · 区级", "xingce": 60, "total": 100},
            {"label": "退役大学生士兵 · 基层及艰苦边远", "xingce": 55, "total": 95},
            {"label": "面向残疾人职位 / 特殊职位", "xingce": 55, "total": 95},
        ],
        "extra": ["公安机关人民警察职位、行政执法类职位：按所属层级划线，且专业科目考试满 45 分"],
        "note": "该年度起选调生职位单列，线与市级机关普通职位相同（60 / 110）。",
    },
    {
        "year": 2019, "announced": "2019-02", "source_kind": "reprint",
        "source_title": "北京公务员考试近五年分数线（中公教育整理，2019 年度条目）",
        "source_url": "https://www.offcn.com/bjgwy/2022/0902/30269.html",
        "normal": {"city": [60, 110], "district": [60, 105], "town": [60, 100], "remote": [55, 95]},
        "special": [
            {"label": "选调生职位", "xingce": 60, "total": 110},
            {"label": "大学生村官等服务基层项目人员 / 退役大学生士兵 · 市级", "xingce": 60, "total": 105},
            {"label": "大学生村官等服务基层项目人员 / 退役大学生士兵 · 区级", "xingce": 60, "total": 100},
            {"label": "大学生村官等服务基层项目人员 / 退役大学生士兵 · 基层及艰苦边远", "xingce": 55, "total": 95},
            {"label": "面向残疾人职位", "xingce": 55, "total": 95},
            {"label": "特殊职位", "xingce": 55, "total": 95},
        ],
        "extra": [
            "北京市公安局职位：按所属层级划线，且专业科目考试不低于 45 分",
            "北京市公安局的选调生职位：按选调生标准划定，且专业科目不低于 45 分",
        ],
        "note": "",
    },
    {
        "year": 2018, "announced": "2018-01", "source_kind": "reprint",
        "source_title": "北京公务员考试近五年分数线（中公教育整理，2018 年度条目）",
        "source_url": "https://www.offcn.com/bjgwy/2022/0902/30269.html",
        "normal": {"city": [60, 110], "district": [60, 105], "town": [60, 100], "remote": [55, 95]},
        "special": [
            {"label": "选调生职位", "xingce": 60, "total": 110},
            {"label": "服务基层项目人员 / 退役大学生士兵 · 市级", "xingce": 60, "total": 105},
            {"label": "服务基层项目人员 / 退役大学生士兵 · 区级", "xingce": 60, "total": 100},
            {"label": "服务基层项目人员 / 退役大学生士兵 · 乡镇街道等基层", "xingce": 55, "total": 95},
        ],
        "extra": [
            "当年行测科目名还叫「行政职业能力倾向测验」",
            "门头沟、平谷、怀柔、密云、延庆的乡镇街道及房山区乡镇等基层职位单独划线：55 / 95",
            "北京市公安局职位按具体职位代码分别划线（部分岗位行测+申论合计 105 / 100 / 95，公安专业科目不低于 45 分）",
        ],
        "note": "该年度还没有「残疾人职位」单列，公安职位是逐职位代码划线，口径与现在不同。",
    },
]

DISCLAIMER = (
    "这是北京市公务员局每年公布的「笔试合格分数线」——进面试名单的资格下限，"
    "不是各岗位的实际进面分。岗位实际进面分官方从不公布（只能从培训机构整理的职位表侧面看），"
    "所以这里只给合格线，不给「某岗位要考多少分」的猜测。"
)


def build():
    years = sorted(YEARS, key=lambda r: -r["year"])
    return {
        "region": REGION,
        "exam": EXAM,
        "tiers": TIERS,
        "disclaimer": DISCLAIMER,
        "years": years,
        "count": len(years),
    }


def check(payload):
    errs = []
    if not payload["years"]:
        errs.append("years 为空")
    for r in payload["years"]:
        if not r.get("source_url") or not r.get("announced"):
            errs.append("%s 缺来源或公布日期" % r.get("year"))
        n = r.get("normal") or {}
        for t in TIERS:
            v = n.get(t["key"])
            if not (isinstance(v, list) and len(v) == 2):
                errs.append("%s 缺少 %s 档" % (r["year"], t["key"]))
                continue
            xc, tot = v
            if not (0 <= xc <= 100 and 0 < tot <= 200):
                errs.append("%s %s 数值越界：%s" % (r["year"], t["key"], v))
            if tot < xc:
                errs.append("%s %s 总分低于行测下限" % (r["year"], t["key"]))
        # 分层单调：市级 >= 区级 >= 乡镇 >= 艰苦边远
        seq = [n.get(t["key"], [0, 0]) for t in TIERS]
        for a, b in zip(seq, seq[1:]):
            if a[1] < b[1] or a[0] < b[0]:
                errs.append("%s 分层线不是递减：%s → %s" % (r["year"], a, b))
    ys = [r["year"] for r in payload["years"]]
    if len(ys) != len(set(ys)):
        errs.append("年度重复")
    return errs


def main():
    only_check = "--check" in sys.argv
    payload = build()
    errs = check(payload)
    if errs:
        print("[校验未通过]")
        for e in errs:
            print("  -", e)
        return 1
    flat = payload["years"][0]["normal"]
    print("[校验通过] %d 个年度（%d–%d）｜最新年度四档：市级 %s / 区级 %s / 乡镇 %s / 艰苦边远 %s"
          % (len(payload["years"]), payload["years"][-1]["year"], payload["years"][0]["year"],
             flat["city"], flat["district"], flat["town"], flat["remote"]))
    if only_check:
        return 0
    os.makedirs(STUDY_DIR, exist_ok=True)
    payload["updated_at"] = __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M")
    tmp = OUT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT_PATH)
    print("[写入]", OUT_PATH, os.path.getsize(OUT_PATH), "B")
    # 提示：数值多年未变这件事本身是有用的信息
    vals = {json.dumps(r["normal"], sort_keys=True) for r in payload["years"]}
    if len(vals) == 1:
        print("[结论] %d 个年度的普通职位分层线完全一致 —— 说明京考的分层口径多年没动过，"
              "合格线不能用来区分年份难度，只能当初筛门槛。" % len(payload["years"]))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
