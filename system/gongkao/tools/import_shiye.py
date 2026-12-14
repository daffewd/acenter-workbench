# -*- coding: utf-8 -*-
"""事业单位公告岗位表导入：xlsx → data/gongkao/shiye/<ann_id>.jsonl。

事业单位没有全国统一报名系统，公告散在人社部 / 各部委网站，岗位表格式也各写各的。
这里按**表头文字**找列（招聘单位 / 岗位代码 / 所需专业 / 学历学位要求 …），
不按固定列号，换一份公告大概率也能直接吃。

用法：
    python system/gongkao/tools/import_shiye.py \
        --xlsx <本地xlsx | http(s) 地址> \
        --ann-id mohrss_20261119_599950 \
        --title "2027年度中国人民银行直属事业单位公开招聘公告" \
        --date 2026-11-19 --url <公告页> --source 事业单位人事管理司 \
        --note "报名 11-23 10:00 ~ 12-03 18:00；年龄≤38 周岁"
"""
import argparse
import datetime as dt
import json
import os
import re
import shutil
import sys
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(BASE)))
SHIYE_DIR = os.path.join(ROOT, "data", "gongkao", "shiye")
SRC_DIR = os.path.join(SHIYE_DIR, "source")
ANN_PATH = os.path.join(SHIYE_DIR, "announcements.json")

HEAD_KEYS = [
    ("unit", ("招聘单位", "招聘单位名称", "单位名称")),
    ("code", ("岗位代码", "职位代码")),
    ("major", ("所需专业", "专业要求", "专业")),
    ("exam", ("笔试专业类别", "笔试类别", "考试类别")),
    ("edu", ("学历学位要求", "学历要求")),
    ("loc", ("工作地点", "工作地")),
    ("intro", ("岗位简介", "岗位描述", "岗位职责")),
    ("cat", ("岗位类别", "职位类别")),
    ("level", ("岗位等级", "岗位级别")),
    ("other", ("其他要求", "补充说明", "备注")),
    ("phone", ("咨询",)),
    ("seats", ("人数",)),
    ("total", ("合计",)),
    ("fresh", ("应届毕业生", "应届")),
    ("social", ("社会人员",)),
]


def _txt(v):
    if v is None:
        return ""
    return re.sub(r"\s+", " ", str(v)).strip()


def _hdr(v):
    """表头比较用：去掉所有空白（「招聘\n单位」→「招聘单位」）。"""
    if v is None:
        return ""
    return re.sub(r"\s+", "", str(v))


def _find_cols(rows, head_idx):
    cols = {}
    for r in range(head_idx, min(head_idx + 4, len(rows))):
        for c, v in enumerate(rows[r]):
            t = _hdr(v)
            if not t:
                continue
            for key, names in HEAD_KEYS:
                if key in cols:
                    continue
                # 「需求人数」是单位合计那一列，逐岗人数在下一层表头的「人数」
                if key == "seats" and t != "人数":
                    continue
                if any(n in t for n in names):
                    # 「学历学位要求」不能被「专业要求」抢先认成 major，反之亦然
                    cols[key] = c
                    break
    return cols


def parse_workbook(path):
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb.worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    head_idx = None
    for i, row in enumerate(rows):
        if any("招聘单位" in _hdr(v) or "单位名称" in _hdr(v) for v in row):
            head_idx = i
            break
    if head_idx is None:
        raise SystemExit("没找到表头（含「招聘单位」的行），无法识别列")
    cols = _find_cols(rows, head_idx)
    missing = [k for k in ("unit", "code", "major", "edu", "seats") if k not in cols]
    if missing:
        raise SystemExit("表头缺关键列：%s；识别到的列：%s" % (missing, cols))

    jobs, last_unit, last_total = [], "", ""
    for row in rows[head_idx + 1:]:
        def cv(key):
            c = cols.get(key)
            if c is None or c >= len(row):
                return ""
            return _txt(row[c])

        unit, code = cv("unit"), cv("code")
        if unit:
            last_unit = unit
        if cv("total"):
            last_total = cv("total")
        if not code or not re.fullmatch(r"\d{2,}", code):
            # 表尾注释行 / 空行
            if unit.startswith("注") or (not unit and not code):
                if unit.startswith("注"):
                    break
            continue
        try:
            seats = int(float(cv("seats") or 0))
        except ValueError:
            seats = 0
        mark = lambda s: "√" in s or s in ("是", "Y", "y", "1")
        jobs.append({
            "code": code, "unit": last_unit, "seats": seats,
            "total_plan": int(float(last_total)) if re.fullmatch(r"\d+(\.0)?", last_total or "") else 0,
            "major": cv("major"), "exam_cat": cv("exam"),
            "fresh": mark(cv("fresh")), "social": mark(cv("social")),
            "edu": cv("edu"), "location": cv("loc"), "intro": cv("intro"),
            "category": cv("cat").replace(" ", ""), "level": cv("level"),
            "other": cv("other"), "phone": cv("phone"),
            "sheet": ws.title,
        })
    return jobs


def _download(url, dest):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0",
        "Referer": "https://www.mohrss.gov.cn/",
    })
    with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f)
    return dest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--xlsx", required=True, help="本地 xlsx 路径，或 http(s) 下载地址")
    ap.add_argument("--ann-id", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--date", default="")
    ap.add_argument("--url", default="")
    ap.add_argument("--attachment", default="")
    ap.add_argument("--source", default="")
    ap.add_argument("--note", default="")
    ap.add_argument("--register-url", default="")
    ap.add_argument("--register-window", default="")
    args = ap.parse_args()

    os.makedirs(SRC_DIR, exist_ok=True)
    xlsx = args.xlsx
    ext = os.path.splitext(xlsx.split("?")[0])[1] or ".xlsx"
    local = os.path.join(SRC_DIR, args.ann_id + ext)
    if re.match(r"^https?://", xlsx):
        print("下载：%s" % xlsx)
        _download(xlsx, local)
    else:
        shutil.copyfile(xlsx, local)
        xlsx = local

    jobs = parse_workbook(local)
    if not jobs:
        raise SystemExit("表里没有解析出岗位行")

    ann_url = args.url
    for j in jobs:
        j["ann_id"] = args.ann_id
        j["uid"] = "%s:%s" % (args.ann_id, j["code"])
        j["ann_url"] = ann_url
        j["source_url"] = ann_url

    out = os.path.join(SHIYE_DIR, args.ann_id + ".jsonl")
    with open(out, "w", encoding="utf-8") as f:
        for j in jobs:
            f.write(json.dumps(j, ensure_ascii=False) + "\n")

    anns = {"anns": []}
    if os.path.isfile(ANN_PATH):
        try:
            anns = json.load(open(ANN_PATH, encoding="utf-8")) or {"anns": []}
        except (OSError, ValueError):
            anns = {"anns": []}
    units = sorted({j["unit"] for j in jobs})
    record = {
        "id": args.ann_id, "title": args.title, "date": args.date,
        "url": ann_url, "attachment": args.attachment or xlsx,
        "attachment_file": os.path.basename(local),
        "source": args.source, "note": args.note,
        "register_url": args.register_url, "register_window": args.register_window,
        "unit_count": len(units), "plan": sum(j["seats"] for j in jobs),
        "job_count": len(jobs),
        "units": units,
        "imported_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    anns["anns"] = [a for a in (anns.get("anns") or []) if a.get("id") != args.ann_id]
    anns["anns"].insert(0, record)
    with open(ANN_PATH, "w", encoding="utf-8") as f:
        json.dump(anns, f, ensure_ascii=False, indent=1)

    print("岗位 %d 条 · 单位 %d 家 · 计 %d 人 → %s" % (
        len(jobs), len(units), record["plan"], out))
    print("公告头：%s" % record["title"])


if __name__ == "__main__":
    sys.path.insert(0, BASE)
    main()
