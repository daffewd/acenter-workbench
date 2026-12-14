# -*- coding: utf-8 -*-
"""把教育部《普通高等学校本科专业目录（2024年）》PDF 解析成结构化索引。

为什么要这份表：`match_positions._kw_hit` 是裸子串匹配，`'法学' in '书法学'` 为真，
法学用户会被归到「美术学类」→ 艺术学门类。有了权威的「专业名 → 专业类 → 门类」，
专业名可以**精确命中**，不必靠子串猜。

数据来源（原件已存 data/gongkao/import/_src/moe_major_2024.pdf）：
    教育部《普通高等学校本科专业目录（2024年）》(教高函〔2024〕6号 附件2)
    https://www.news.cn/edu/20240319/91ed6bedbf2b4cddbcdc6234f09d1a25/
    2024031991ed6bedbf2b4cddbcdc6234f09d1a25_22cdabf775600e4fd8a37865e541d2f476.pdf

PDF 文本是「一行一个单元格」的流的，列顺序固定：
    序号 / 门类、专业类 / 专业代码 / 专业名称 / 学位授予门类 / 修业年限 / [增设年度]
所以用「专业代码」当锚点最稳：它前一格是专业类，后一格是专业名称；
门类 PDF 里没有单独的列（只有学位授予门类，一个专业可授多个），
按**专业代码前两位**取值（01 哲学 … 13 艺术学），这是目录自身的编码规则。

产出 data/gongkao/import/major_index.json：
    majors   专业名 → {code, cls, cls_code, cat, cat_name}
    classes  类名 → {code, cat, cat_name, majors:[...]}
    names    专业名列表（按目录顺序）
    _meta    来源 / 页数 / 条数 / 校验信息

用法：python system/gongkao/tools/build_major_index.py [--check]
"""
import json
import os
import re
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
SRC = os.path.join(ROOT, "data", "gongkao", "import", "_src", "moe_major_2024.pdf")
# 研究生目录：教育部《研究生教育学科专业目录（2022年）》的一级学科 + 专业学位类别，
# 共 181 条。没有官方 PDF 直解，用第三方按官方目录转换的 JSON（条目已抽查：
# 0810 信息与通信工程 / 0812 计算机科学与技术 / 0854 电子信息 / 1256 工程管理 均对得上）。
# ⚠️ 研究生代码与本科代码是两套体系（研究生 0807 是动力工程，本科 0807 是电子信息类），
#    所以 grad 只用来「专业名 → 门类」，不映射到本科专业类。
GRAD_SRC = os.path.join(ROOT, "data", "gongkao", "import", "_src", "master_gh.json")
OUT = os.path.join(ROOT, "data", "gongkao", "import", "major_index.json")

# 目录编码规则：前两位 = 学科门类
CATEGORY = {
    "01": "哲学", "02": "经济学", "03": "法学", "04": "教育学", "05": "文学",
    "06": "历史学", "07": "理学", "08": "工学", "09": "农学", "10": "医学",
    "11": "军事学", "12": "管理学", "13": "艺术学", "14": "交叉学科",
}

# 目录里绝大多数是 6 位；2018 年增设的一批小语种用的是 7 位（0502100T 语言学、
# 0502101T 塔玛齐格特语…），照官方原样收，别按 6 位硬卡掉。
CODE_RE = re.compile(r'^\d{6,7}[TK]{0,2}$')
YEAR_RE = re.compile(r'^(19|20)\d{2}$')
NOISE = {"序号", "门类、专业类", "专业代码", "专业名称", "学位授予", "门类",
         "修业年限", "增设", "年度", "附件", "2"}


def read_lines():
    from pypdf import PdfReader
    rd = PdfReader(SRC)
    lines = []
    for p in rd.pages:
        for ln in (p.extract_text() or "").splitlines():
            s = ln.strip()
            if s:
                lines.append(s)
    return lines, len(rd.pages)


def parse(lines):
    majors, classes = [], {}
    last_cls = ""
    i = 0
    while i < len(lines):
        ln = lines[i]
        if CODE_RE.match(ln):
            # 往回找最近的「XX类」当专业类（跳过序号/表头噪声）
            cls = last_cls
            for k in range(i - 1, max(-1, i - 4), -1):
                if lines[k].endswith("类") and not CODE_RE.match(lines[k]):
                    cls = lines[k]
                    break
            name = lines[i + 1] if i + 1 < len(lines) else ""
            # 专业名后面偶尔会立刻接「四年」，正常情况下是学位授予门类
            if name.endswith("类") or YEAR_RE.match(name) or name in ("四年", "五年"):
                name = ""
            if name and not CODE_RE.match(name):
                cat = ln[:2]
                rec = {
                    "code": ln,
                    "name": name,
                    "cls": cls,
                    "cls_code": ln[:4],
                    "cat": cat,
                    "cat_name": CATEGORY.get(cat, ""),
                }
                majors.append(rec)
                last_cls = cls
                classes.setdefault(cls, {"code": ln[:4], "cat": cat,
                                         "cat_name": CATEGORY.get(cat, ""), "majors": []})
                classes[cls]["majors"].append(name)
        i += 1
    return majors, classes


def build_grad():
    """研究生一级学科 / 专业学位类别 → {code, cat, cat_name}。"""
    if not os.path.exists(GRAD_SRC):
        return {}
    out = {}
    for x in json.load(open(GRAD_SRC, encoding="utf-8")):
        code = str(x.get("专业代码") or "").strip()
        name = str(x.get("专业名称") or "").strip()
        if not code or not name:
            continue
        cat = code[:2]
        out[name] = {"code": code, "cat": cat, "cat_name": CATEGORY.get(cat, "")}
    return out


def main():
    if not os.path.exists(SRC):
        print("缺少原件：%s（先下载教育部 2024 目录 PDF）" % SRC)
        return 2
    lines, pages = read_lines()
    majors, classes = parse(lines)
    grad = build_grad()

    dup = [n for n, c in Counter(m["name"] for m in majors).items() if c > 1]
    no_cat = [m for m in majors if not m["cat_name"]]

    index = {
        "_meta": {
            "source": "教育部《普通高等学校本科专业目录（2024年）》(教高函〔2024〕6号 附件2)",
            "source_url": ("https://www.news.cn/edu/20240319/91ed6bedbf2b4cddbcdc6234f09d1a25/"
                           "2024031991ed6bedbf2b4cddbcdc6234f09d1a25_22cdabf775600e4fd8a37865e541d2f476.pdf"),
            "pdf_pages": pages,
            "major_count": len(majors),
            "class_count": len(classes),
            "grad_count": len(grad),
            "grad_source": ("教育部《研究生教育学科专业目录（2022年）》一级学科 + 专业学位类别"
                            "（第三方按官方目录转换，已抽查关键条目）"),
            "dup_names": dup,
            "note": ("门类取自专业代码前两位（目录编码规则）；专业类取自 PDF「门类、专业类」列。"
                     "专业名精确匹配用这张表，别再靠子串猜。"
                     "grad 段只做「研究生专业名 → 门类」，研究生代码与本科代码不是一套体系。"),
        },
        "majors": {m["name"]: {k: m[k] for k in ("code", "cls", "cls_code", "cat", "cat_name")}
                   for m in majors},
        "classes": classes,
        "grad": grad,
        "names": [m["name"] for m in majors],
    }
    # 同名专业（不同类下有同名）保留第一个，冲突写进 _meta 便于核对
    if dup:
        first = {}
        for m in majors:
            if m["name"] in dup and m["name"] not in first:
                first[m["name"]] = m["cls"]
        index["_meta"]["dup_first_class"] = first

    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(index, fh, ensure_ascii=False, indent=1)

    print("页数 %d · 专业 %d · 专业类 %d · 研究生学科/专业学位 %d"
          % (pages, len(majors), len(classes), len(grad)))
    print("门类分布:", dict(Counter(m["cat_name"] for m in majors)))
    if dup:
        print("同名专业 %d 个:" % len(dup), dup[:12])
    if no_cat:
        print("⚠️ 门类识别失败 %d 条:" % len(no_cat), no_cat[:5])
    print("→", os.path.relpath(OUT, ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
