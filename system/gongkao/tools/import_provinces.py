# -*- coding: utf-8 -*-
"""省考职位表导入：把各省的 xls/xlsx 职位表映射成与国考一致的结构。

已支持：北京（京考）、天津、山东、江苏、浙江。

⚠️ 表头**按省精确匹配**，不做模糊匹配。原因（都是实测踩到的）：
  · 天津的代码列叫「代码」，模糊匹配会串到「地区代码」「单位代码」上；
  · 山东/江苏的「专业」拆成了「大学专科专业要求 / 大学本科专业要求 / 研究生专业要求」，
    模糊匹配只会命中第一列，硕士画像的专业就白丢了。

层级（市级/区级/县级/街乡级）各省口径不同，只按各省原文可证实的规则推，推不出就留空：
  · 北京：职位层级列（市级机关 / 区级机关 / 乡镇街道基层）
  · 天津：职位层级列（市级机关内设机构 / 区级机关所属单位 / 街道 / 乡镇）
  · 江苏：隶属关系列（市 / 县 / 乡镇）
  · 山东：公共科目笔试类别列 A/B/C 类（A=市级机关、B=县市区及市属基层、C=乡镇街道，
          见山东省考公告原文），表里若有「单位层级」列则优先用它
  · 浙江：无层级列。只把「职位大类=基层类/优秀村干部类」判为街乡级，其余留空（不猜）

产物
----
data/gongkao/provinces/<code>.jsonl   统一结构的岗位（字段同国考 positions.jsonl，另加 prov/prov_name/level3/district）
data/gongkao/provinces/meta.json      各省导入状态（岗位数、层级分布、来源文件、导入时间）

用法
----
  python tools/import_provinces.py --prov sd          # 导入某省（自动扫 import/provinces/ 下的文件）
  python tools/import_provinces.py --all              # 五省全导
  python tools/import_provinces.py --list             # 只看现状
  python tools/import_provinces.py --prov bj --src "D:/.../xxx.xls"
"""
import argparse
import glob
import json
import os
import re
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(BASE))
OUT_DIR = os.path.join(ROOT, "data", "gongkao", "provinces")
SRC_DIR = os.path.join(ROOT, "data", "gongkao", "import", "provinces")
META_PATH = os.path.join(OUT_DIR, "meta.json")

# 省考范围（用户指定：京津鲁苏浙）。files 为相对 SRC_DIR 的 glob
PROVINCES = [
    {"code": "bj", "name": "北京", "exam": "2027京考", "short": "京考",
     "files": ["bj.xls", "bj.xlsx"]},
    {"code": "tj", "name": "天津", "exam": "2027天津市考", "short": "津考",
     "files": ["tj_*.xlsx", "tj_*.xls"]},
    {"code": "sd", "name": "山东", "exam": "2027山东省考", "short": "鲁考",
     "files": ["sd_*.xls", "sd_*.xlsx"], "note": "省直 + 16 市分开发布"},
    {"code": "js", "name": "江苏", "exam": "2027江苏省考", "short": "苏考",
     "files": ["js_*.xls", "js_*.xlsx", "_unz/js_*/*.xls", "_unz/js_*/*.xlsx"],
     "note": "省级机关 + 13 市 + 监狱戒毒系统"},
    {"code": "zj", "name": "浙江", "exam": "2027浙江省考", "short": "浙考",
     "files": ["zj_*.xlsx", "zj_*.xls"], "note": "全省一张表（分三个 sheet）"},
]
PROV_BY_CODE = {p["code"]: p for p in PROVINCES}

# ---------------------------------------------------------------- 表头（精确）
# 键 = 统一字段；值 = 原表里可能出现的确切列名（比较前会去掉空白/换行）
PROV_HEADERS = {
    "tj": {
        "job_code": ["代码"],
        "dept_name": ["招考单位"],
        "agency": ["招考部门"],
        "position_name": ["招考职位"],
        "position_desc": ["职位简介"],
        "headcount": ["招考人数"],
        "edu_deg": ["学历学位"],
        "major": ["专业"],
        "target": ["招考对象"],
        "political": ["政治面貌"],
        "age": ["年龄"],
        "gender": ["性别"],
        "grassroots_years": ["工作经历要求"],
        "lang": ["外语水平要求"],
        "cert": ["资格证书"],
        "hukou": ["户别要求"],
        "other": ["其他资格条件"],
        "exam_cat": ["公共科目类型"],
        "prof_test": ["专业科目"],
        "org_type": ["职位性质"],
        "position_attr": ["职位类别"],
        "org_level": ["职位层级"],
    },
    "sd": {
        "dept_name": ["招录机关"],
        "agency": ["用人单位"],
        "org_level_unit": ["单位层级"],
        "job_code": ["职位代码"],
        "position_name": ["职位名称"],
        "org_type": ["职位性质"],
        "position_attr": ["职位类别"],
        "position_attr2": ["职位属性"],
        "exam_cat": ["公共科目笔试类别", "公共科目考试类别"],
        "position_desc": ["职位简介"],
        "headcount": ["招录计划"],
        "target": ["招录对象"],
        "education": ["学历要求"],
        "degree": ["学位要求"],
        "major_sub": ["大学专科专业要求", "大学本科专业要求", "研究生专业要求"],
        "gender": ["性别要求"],
        "hukou": ["户籍或生源地要求"],
        "political": ["政治面貌"],
        "grassroots_years": ["基层工作最低年限"],
        "prof_test": ["是否需要专业科目考试", "是否在面试阶段组织专业能力测试"],
        "work_place": ["工作地点"],
        "remark": ["备注"],
        "website": ["单位信息发布网站"],
        "phone": ["咨询电话1", "咨询电话"],
    },
    "js": {
        "org_level": ["隶属关系"],
        "region_code": ["地区代码"],
        "region_name": ["地区名称"],
        "unit_code": ["单位代码"],
        "dept_name": ["单位名称"],
        "job_code": ["职位代码"],
        "position_name": ["职位名称"],
        "position_desc": ["职位简介"],
        "exam_cat": ["考试类别"],
        "interview_ratio": ["开考比例"],
        "headcount": ["招考人数"],
        "education": ["学历"],
        "major": ["专业"],
        "other": ["其它", "其他"],
    },
    "zj": {
        "dept_name": ["招录机关名称"],
        "job_code": ["职位代码"],
        "position_name": ["职位名称"],
        "position_attr": ["职位属性"],
        "exam_cat": ["职位大类"],
        "position_sub": ["职位小类"],
        "headcount": ["考录人数"],
        "phone": ["咨询电话"],
        "position_desc": ["职位简介"],
        "education": ["学历要求"],
        "degree": ["学位要求"],
        "target": ["现有身份要求"],
        "political": ["政治面貌要求"],
        "nation": ["民族要求"],
        "age": ["年龄要求"],
        "major": ["专业要求"],
        "prof_test": ["是否加试专业"],
        "remark": ["备注"],
    },
}

# 北京仍用原来的模糊别名（已验证导入 1446 岗，不动它）
BJ_ALIASES = {
    "job_code": ["职位代码", "职位编码", "岗位代码"],
    "dept_name": ["单位名称", "招录机关", "招考单位", "用人单位"],
    "agency": ["用人部门", "内设机构", "部门名称"],
    "org_type": ["机构性质", "单位性质"],
    "position_name": ["职位名称", "岗位名称"],
    "org_level": ["职位层级", "机构层级", "岗位层级"],
    "position_attr": ["职位类别", "岗位类别"],
    "position_desc": ["职位简介", "岗位简介", "职位描述"],
    "headcount": ["招考人数", "招录人数", "计划人数"],
    "education": ["学历要求", "学历"],
    "degree": ["学位要求", "学位"],
    "major": ["专业要求", "专业"],
    "political": ["政治面貌"],
    "other": ["其它条件", "其他条件", "其他要求", "其它要求"],
    "prof_test": ["是否组织专业能力测试", "专业能力测试"],
    "interview_ratio": ["面试人数与计划录用人数的比例", "面试比例"],
    "grassroots_years": ["基层工作经历最低年限", "基层工作经历", "工作年限"],
    "phone": ["考生咨询电话", "咨询电话"],
    "website": ["单位网站", "网站"],
    "remark": ["备注", "说明"],
}

BJ_DISTRICTS = ["东城", "西城", "朝阳", "海淀", "丰台", "石景山", "门头沟", "房山",
                "通州", "顺义", "昌平", "大兴", "怀柔", "平谷", "密云", "延庆"]

BJ_LEVEL_MAP = [
    ("市级机关", "市级"),
    ("区级机关", "区级"),
    ("艰苦边远地区乡镇街道基层", "街乡级"),
    ("乡镇街道基层", "街乡级"),
]

# 通用：从文本里认「XX区 / XX县 / XX市」
DISTRICT_RE = re.compile(r"([\u4e00-\u9fa5]{2,4}(?:区|县|市))")

# 「无要求 / 不限」这类不用写进其它条件
NOISE = {"", "无", "无要求", "不限", "否", "无限制", "无无", "不限。"}


def _norm_header(s):
    return re.sub(r"[\s\n\r\u3000]+", "", str(s or ""))


def _cell(row, i):
    if i is None or i >= len(row):
        return ""
    v = row[i]
    if isinstance(v, float) and v == int(v):
        v = int(v)
    return str(v).strip()


def level_of_bj(raw):
    for k, v in BJ_LEVEL_MAP:
        if k in (raw or ""):
            return v
    return ""


def _district_from(*texts):
    for t in texts:
        m = DISTRICT_RE.search(t or "")
        if m:
            return m.group(1)
    return ""


def read_xls(path):
    """→ [(sheet_name, rows)]，rows 为二维表（保留原值）。"""
    if path.lower().endswith(".xlsx"):
        try:
            from openpyxl import load_workbook
        except ImportError:
            sys.exit("需要 openpyxl 读 .xlsx：pip install openpyxl")
        wb = load_workbook(path, read_only=True, data_only=True)
        out = []
        for ws in wb.worksheets:
            out.append((ws.title, [list(r) for r in ws.iter_rows(values_only=True)]))
        wb.close()
        return out
    try:
        import xlrd
    except ImportError:
        sys.exit("需要 xlrd 读 .xls（工作台仓库用 user site-packages）：\n"
                 "  PYTHONPATH=\"<PYTHON_SITE_PACKAGES>\"")
    bk = xlrd.open_workbook(path)
    out = []
    for sn in bk.sheet_names():
        sh = bk.sheet_by_name(sn)
        out.append((sn, [[sh.cell_value(r, c) for c in range(sh.ncols)]
                         for r in range(sh.nrows)]))
    return out


def _find_header(rows, prov, max_scan=8):
    """→ (表头行号, {字段: 列号/列号列表})"""
    spec = PROV_HEADERS.get(prov)
    for i in range(min(max_scan, len(rows))):
        hs = [_norm_header(h) for h in rows[i]]
        if prov == "bj":
            idx = {}
            for field, keys in BJ_ALIASES.items():
                for j, h in enumerate(hs):
                    if not h:
                        continue
                    if any(h == k or (k in h and len(h) <= len(k) + 6) for k in keys):
                        idx[field] = j
                        break
            mapped = idx
        else:
            idx = {}
            for field, names in spec.items():
                cols = [j for j, h in enumerate(hs) if h and h in names]
                if len(cols) == 1:
                    idx[field] = cols[0]
                elif cols:
                    idx[field] = cols            # 多列（如三档专业要求）
            mapped = idx
        if "job_code" in mapped and "position_name" in mapped:
            return i, mapped
    return None, {}


def _get(row, idx, field, default=""):
    i = idx.get(field)
    if isinstance(i, list):
        return default
    return _cell(row, i) or default


def _get_multi(row, idx, field):
    """多列字段 → [(列名提示, 值)]"""
    i = idx.get(field)
    if i is None:
        return []
    cols = i if isinstance(i, list) else [i]
    out = []
    for c in cols:
        v = _cell(row, c)
        if v and v not in NOISE:
            out.append(v)
    return out


def _join_cond(parts, sep="；"):
    seen, out = set(), []
    for label, v in parts:
        v = (v or "").strip()
        if not v or v in NOISE or v in seen:
            continue
        seen.add(v)
        out.append(("%s：%s" % (label, v)) if label else v)
    return sep.join(out)


def _split_edu_deg(raw):
    """天津的「学历学位」是一列，写成「研究生;硕士以上学位」。"""
    if not raw:
        return "", ""
    for sep in (";", "；", "、"):
        if sep in raw:
            a, b = raw.split(sep, 1)
            return a.strip(), b.strip()
    return raw.strip(), ""


def resolve_level(prov, row, idx, sheet_name):
    """→ (统一层级, 原表原文)"""
    if prov == "bj":
        raw = _get(row, idx, "org_level")
        return level_of_bj(raw), raw

    if prov == "js":
        raw = _get(row, idx, "org_level")
        m = {"市": "市级", "县": "县级", "乡镇": "街乡级",
             "省": "省级", "区": "区级"}
        for k in ("乡镇", "省", "市", "县", "区"):
            if raw.startswith(k):
                return m[k], raw
        return "", raw

    if prov == "tj":
        raw = _get(row, idx, "org_level")
        if raw.startswith("市级"):
            return "市级", raw
        if raw.startswith("区级"):
            return "区级", raw
        if raw.startswith(("街道", "乡镇")):
            return "街乡级", raw
        return "", raw

    if prov == "sd":
        raw_unit = _get(row, idx, "org_level_unit")
        if raw_unit:
            for k, v in (("省", "省级"), ("市", "市级"), ("县", "县级"),
                         ("区", "区级"), ("乡镇", "街乡级"), ("街道", "街乡级")):
                if raw_unit.startswith(k):
                    return v, raw_unit
        # A/B/C 类 → 层级，依据山东省考公告：A=市级机关、B=县市区及市属基层、C=乡镇（街道）
        cat = _get(row, idx, "exam_cat")
        m = {"A": "市级", "B": "县级", "C": "街乡级"}
        if cat[:1] in m:
            return m[cat[:1]], cat + ("（按申论卷类推断）" if not raw_unit else "")
        return "", raw_unit

    if prov == "zj":
        raw = _get(row, idx, "exam_cat")
        # 只认能确定的：基层类 / 优秀村干部类 = 乡镇（街道）机关
        if raw in ("基层类", "优秀村干部类"):
            return "街乡级", raw
        return "", raw

    return "", ""


def parse_sheet(sheet_name, rows, prov, src_name=""):
    hdr_i, idx = _find_header(rows, prov)
    if hdr_i is None:
        return []
    if "job_code" not in idx or "position_name" not in idx:
        return []
    if "dept_name" not in idx:
        return []

    service = "无限制"
    if "退役" in sheet_name:
        service = "退役大学生士兵"
    elif "基层项目" in sheet_name or "乡村振兴" in sheet_name:
        service = "服务基层项目人员"
    elif "残疾人" in sheet_name:
        service = "残疾人"
    elif "特殊" in sheet_name:
        service = "特殊职位"

    jobs, seen = [], set()
    city_hint = ""
    m = re.match(r"(\d{4})年度(\S+?)(?:市|省|各级)", str(rows[0][0]) if rows and rows[0] else "")
    if m:
        city_hint = m.group(2)

    for r in range(hdr_i + 1, len(rows)):
        row = rows[r]
        code = _get(row, idx, "job_code")
        name = _get(row, idx, "position_name")
        dept = _get(row, idx, "dept_name")
        if not code or not name or not dept:
            continue

        # uid：能拿到地区/单位代码就拼进去，避免各市职位代码重号
        parts = [p for p in (_get(row, idx, "region_code"),
                             _get(row, idx, "unit_code"), code) if p]
        uid = "%s|%s" % (prov, "|".join(parts))
        if uid in seen:
            continue
        seen.add(uid)

        agency = _get(row, idx, "agency")
        raw_level, level = "", ""
        lv, raw = resolve_level(prov, row, idx, sheet_name)

        # 专业：多列（专科/本科/研究生）合并，保留档位标签
        major_vals = _get_multi(row, idx, "major_sub")
        if major_vals:
            labels = ["专科", "本科", "研究生"]
            major = "；".join("%s：%s" % (labels[k], v) if len(major_vals) == 3 else v
                             for k, v in enumerate(major_vals))
        else:
            major = _get(row, idx, "major")

        education = _get(row, idx, "education")
        degree = _get(row, idx, "degree")
        if prov == "tj":
            education, degree = _split_edu_deg(_get(row, idx, "edu_deg"))

        other = _get(row, idx, "other") or _get(row, idx, "remark")
        political = _get(row, idx, "political")
        grassroots = _get(row, idx, "grassroots_years")
        gender_req = _get(row, idx, "gender")

        # 江苏把硬条件全写在「其它」一列里（相应学位 5650、中共党员 412、基层经历 39、男性 2016），
        # 不抽出来就等于这些条件不存在 —— 会出现「限女性的岗也算可报」。
        if prov == "js":
            blob = " ".join([other, _get(row, idx, "remark")])
            if not political and "中共党员" in blob:
                political = "中共党员"
            if not degree and "相应学位" in blob:
                degree = "与最高学历相对应的学位"
            if not grassroots:
                m2 = re.search(r"(一|二|两|三|四|五|\d)\s*年以上基层工作经历", blob)
                if m2:
                    grassroots = m2.group(0)
            if not gender_req:
                for tok in re.split(r"[，,；;、\s]+", blob):
                    if tok in ("男", "男性", "限男性") or "限男性" in tok:
                        gender_req = "男"
                        break
                    if tok in ("女", "女性", "限女性") or "限女性" in tok:
                        gender_req = "女"
                        break

        # 匹配器用不到的硬条件也不能丢，统一塞进「其它条件」给前端展示
        extra = _join_cond([
            ("性别", _get(row, idx, "gender")),
            ("年龄", _get(row, idx, "age")),
            ("民族", _get(row, idx, "nation")),
            ("户籍", _get(row, idx, "hukou")),
            ("证书", _get(row, idx, "cert")),
            ("外语", _get(row, idx, "lang")),
        ])
        other_cond = "；".join(x for x in (other, _get(row, idx, "remark"), extra) if x)
        # 去重（备注可能和 other 是同一列）
        if other_cond.count(_get(row, idx, "remark")) > 1 and _get(row, idx, "remark"):
            other_cond = "；".join(dict.fromkeys(x for x in (other, extra) if x))

        if prov == "js":
            district = _get(row, idx, "region_name")
        elif prov == "sd":
            district = _get(row, idx, "work_place")
        else:
            district = _district_from(dept, agency)

        jobs.append({
            "uid": uid,
            "prov": prov,
            "prov_name": PROV_BY_CODE[prov]["name"],
            "exam_id": PROV_BY_CODE[prov]["exam"],
            "sheet": sheet_name,
            "src_file": os.path.basename(src_name),
            "dept_code": "|".join(parts),
            "dept_name": dept,
            "agency": agency,
            "org_type": _get(row, idx, "org_type"),
            "position_name": name,
            "position_attr": "·".join(x for x in (_get(row, idx, "position_attr"),
                                                 _get(row, idx, "position_attr2"),
                                                 _get(row, idx, "position_sub")) if x),
            "position_dist": raw_level,
            "position_desc": _get(row, idx, "position_desc"),
            "job_code": code,
            "org_level": lv,
            "level_raw": raw,
            "exam_category": _get(row, idx, "exam_cat"),
            "headcount": _get(row, idx, "headcount") or "0",
            "major": major,
            "education": education,
            "degree": degree,
            "political": political,
            "grassroots_years": grassroots,
            "gender_req": gender_req,
            "service_project": service,
            "prof_test": _get(row, idx, "prof_test"),
            "interview_ratio": _get(row, idx, "interview_ratio"),
            "work_city": PROV_BY_CODE[prov]["name"],
            "hukou_city": _get(row, idx, "hukou"),
            "district": district,
            "city_hint": city_hint,
            "other_cond": other_cond,
            "phone1": _get(row, idx, "phone"),
            "dept_website": _get(row, idx, "website"),
            "remark": other_cond,
        })
    return jobs


def _sources(prov):
    """→ 该省所有源文件绝对路径（去重、排序）"""
    out = []
    for pat in PROV_BY_CODE[prov]["files"]:
        for p in sorted(glob.glob(os.path.join(SRC_DIR, pat))):
            if p not in out:
                out.append(p)
    return out


def import_one(prov_code, explicit_src=None, quiet=False):
    prov = PROV_BY_CODE.get(prov_code)
    if not prov:
        raise SystemExit("未知省份 code：%s（可选 %s）" % (prov_code, [p["code"] for p in PROVINCES]))
    files = [explicit_src] if explicit_src else _sources(prov_code)
    if not files:
        print("[%s] 没有源文件（先跑 tools/fetch_province_tables.py 或 fetch_sd_positions.py）" % prov["name"])
        return None

    all_jobs, sheets = [], []
    for f in files:
        try:
            for sn, rows in read_xls(f):
                jobs = parse_sheet(sn, rows, prov_code, f)
                if jobs:
                    all_jobs.extend(jobs)
                    sheets.append("%s/%s" % (os.path.basename(f), sn))
        except SystemExit:
            raise
        except Exception as e:
            print("  ! 跳过 %s：%s" % (os.path.basename(f), e))
    if not all_jobs:
        raise SystemExit("一个岗位都没解析出来，检查表结构：%s" % files)

    # 跨文件去重（同一岗位可能在省直表与市表里都出现）
    uniq, seen = [], set()
    for j in all_jobs:
        if j["uid"] in seen:
            continue
        seen.add(j["uid"])
        uniq.append(j)
    all_jobs = uniq

    os.makedirs(OUT_DIR, exist_ok=True)
    out_path = os.path.join(OUT_DIR, "%s.jsonl" % prov_code)
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        for j in all_jobs:
            f.write(json.dumps(j, ensure_ascii=False) + "\n")
    os.replace(tmp, out_path)

    meta = {}
    if os.path.isfile(META_PATH):
        try:
            meta = json.load(open(META_PATH, encoding="utf-8"))
        except ValueError:
            meta = {}
    lvl = {}
    for j in all_jobs:
        k = j["org_level"] or "未标注"
        lvl[k] = lvl.get(k, 0) + 1
    head_total = 0
    for j in all_jobs:
        try:
            head_total += int(float(j["headcount"]))
        except ValueError:
            pass
    src_label = os.path.basename(files[0])
    if len(files) > 1:
        src_label = "%s 等 %d 个文件" % (src_label, len(files))
    meta[prov_code] = {
        "code": prov_code, "name": prov["name"], "exam": prov["exam"],
        "total": len(all_jobs), "heads": head_total, "levels": lvl,
        "sheets": sorted(set(sheets)),
        "source": src_label,
        "files": [os.path.basename(f) for f in files],
        "imported_at": time.strftime("%Y-%m-%d %H:%M"),
    }
    with open(META_PATH, "w", encoding="utf-8", newline="\n") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    if not quiet:
        print("[%s·%s] %d 个岗位 / %d 人  ← %d 个文件"
              % (prov["name"], prov["exam"], len(all_jobs), head_total, len(files)))
        print("  层级：%s" % json.dumps(lvl, ensure_ascii=False))
        districts = {}
        for j in all_jobs:
            d = j.get("district") or ""
            if d:
                districts[d] = districts.get(d, 0) + 1
        top = sorted(districts.items(), key=lambda x: -x[1])[:6]
        print("  地区 top：%s" % json.dumps(dict(top), ensure_ascii=False))
    return meta[prov_code]


def list_status():
    meta = {}
    if os.path.isfile(META_PATH):
        try:
            meta = json.load(open(META_PATH, encoding="utf-8"))
        except ValueError:
            meta = {}
    for p in PROVINCES:
        m = meta.get(p["code"])
        if m:
            print("  %-4s %-4s %-14s %5d 岗 / %5d 人  %s  ← %s"
                  % (p["code"], p["name"], p["exam"], m["total"], m.get("heads", 0),
                     json.dumps(m["levels"], ensure_ascii=False), m["source"]))
        else:
            print("  %-4s %-4s %-14s  未导入" % (p["code"], p["name"], p["exam"]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", help="单个职位表文件路径")
    ap.add_argument("--prov", default="", help="省份 code：bj/tj/sd/js/zj")
    ap.add_argument("--all", action="store_true", help="五省全导")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    if args.list:
        list_status()
        return
    if args.all:
        for p in PROVINCES:
            try:
                import_one(p["code"])
            except SystemExit as e:
                print("  ! %s：%s" % (p["name"], e))
        return
    if not args.prov:
        ap.error("要么给 --prov，要么用 --all / --list")
    import_one(args.prov, explicit_src=args.src)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
