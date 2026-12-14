# -*- coding: utf-8 -*-
"""公考助手 · 报名信息（报名系统要逐格填的那些字段）

为什么要单独存：省考/国考报名表每次都要重复填身份证、手机号、毕业学校、学位……
这些字段里有一半是敏感信息，所以**整包加密**后落盘，密钥由 Windows DPAPI 管
（`CryptProtectData` 绑定当前 Windows 用户 + 当前机器：文件被拷到别的机器/别的
账户下解不开，也不需要用户每次输口令）。

存储：`data/gongkao/reg_form.enc.json` = {"v":1, "updated": "...", "cipher": "dpapi:<base64>"}

取舍：接口只在本机 127.0.0.1 上（gongkao 子应用不对外监听），所以 `GET` 直接回明文
给前端做「一键复制」；真正的防护是「磁盘上不是明文」+「离开这台机器解不开」。
敏感字段（身份证/手机/邮箱/地址…）前端默认打码显示，点「显示」才展开。
"""
import base64
import ctypes
import datetime
import json
import os
from ctypes import wintypes

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), "data", "gongkao")
STORE_PATH = os.path.join(DATA_DIR, "reg_form.enc.json")

CRYPTPROTECT_UI_FORBIDDEN = 0x1

# ---------------------------------------------------------------- 专业选项
# 报名系统那几个「专业门类 / 类别 / 所学专业」是三级联动下拉（08 工学 → 0807 电子信息类 →
# 080703 通信工程），选项直接取教育部《本科专业目录（2024）》索引（与选岗匹配同一份数据），
# 不自己编码。索引读不到就返回空列表 —— 前端 sb.sel 为空时退化成文本框，仍然能填。

MAJOR_INDEX_PATH = os.path.join(DATA_DIR, "import", "major_index.json")
_MAJOR_IDX = None


def _major_index():
    global _MAJOR_IDX
    if _MAJOR_IDX is None:
        try:
            with open(MAJOR_INDEX_PATH, encoding="utf-8") as f:
                _MAJOR_IDX = json.load(f)
        except Exception:                                   # noqa: BLE001
            _MAJOR_IDX = {}
    return _MAJOR_IDX


def _opts(kind):
    """kind: cat(门类 13) / cls(本科专业类 93) / major(本科专业 816) / grad(研究生学科 181)"""
    idx = _major_index()
    out = []
    if kind == "cat":
        seen = {}
        for m in (idx.get("majors") or {}).values():
            c = m.get("cat"), m.get("cat_name")
            if c[0] and c[0] not in seen:
                seen[c[0]] = c[1] or ""
        out = ["%s %s" % (k, v) for k, v in seen.items()]
    elif kind == "cls":
        for name, c in (idx.get("classes") or {}).items():
            out.append("%s %s" % (c.get("code", ""), name))
    elif kind == "major":
        for name, m in (idx.get("majors") or {}).items():
            out.append("%s %s" % (m.get("code", ""), name))
    elif kind == "grad":
        for name, g in (idx.get("grad") or {}).items():
            out.append("%s %s" % (g.get("code", ""), name))
    return sorted(set(x for x in out if x.strip()))


_CAT_OPTS = _opts("cat")          # 本科 12 个门类（本科目录里没有军事学，所以是 12 不是 13）
_CLS_OPTS = _opts("cls")
_MAJ_OPTS = _opts("major")
_GRAD_OPTS = _opts("grad")


def _grad_cat_opts():
    """研究生门类比本科多两个：11 军事学、14 交叉学科（本科目录不设这两类）。"""
    seen = {}
    for g in (_major_index().get("grad") or {}).values():
        if g.get("cat") and g["cat"] not in seen:
            seen[g["cat"]] = g.get("cat_name") or ""
    return sorted("%s %s" % (k, v) for k, v in seen.items())


_GRAD_CAT_OPTS = _grad_cat_opts()

# 字段定义是唯一事实源：前端按这里渲染表单，加字段只改这个列表。
# k=存储键 label=中文名 req=报名系统必填 sel=下拉选项（不给就是文本框）
# secret=敏感字段（默认打码，点「显示」展开）area=多行
FIELDS = [
    {"g": "基本信息", "k": "name", "label": "姓名", "req": 1},
    {"g": "基本信息", "k": "id_card", "label": "身份证号", "req": 1, "secret": 1},
    {"g": "基本信息", "k": "birth", "label": "出生年月", "req": 1, "hint": "1997-10"},
    {"g": "基本信息", "k": "gender", "label": "性别", "req": 1, "sel": ["男", "女"]},
    {"g": "基本信息", "k": "nation", "label": "民族", "req": 1,
     "sel": ["汉族", "蒙古族", "回族", "藏族", "维吾尔族", "苗族", "彝族", "壮族", "满族",
             "朝鲜族", "侗族", "瑶族", "白族", "土家族", "其他"]},
    {"g": "基本信息", "k": "political", "label": "政治面貌", "req": 1,
     "sel": ["中共党员", "中共预备党员", "共青团员", "群众", "民主党派", "无党派人士"]},
    {"g": "基本信息", "k": "marriage", "label": "婚姻状况", "req": 1,
     "sel": ["未婚", "已婚", "离异", "丧偶"]},
    {"g": "基本信息", "k": "hukou", "label": "户籍所在地", "secret": 1},
    {"g": "基本信息", "k": "source_place", "label": "生源地", "hint": "省 / 市，如「山东 济南」"},

    {"g": "联系方式", "k": "mobile", "label": "移动电话", "req": 1, "secret": 1,
     "hint": "报名期间必须保持开机"},
    {"g": "联系方式", "k": "phone", "label": "联系电话", "secret": 1, "hint": "座机记得带区号"},
    {"g": "联系方式", "k": "email", "label": "电子邮箱", "secret": 1},
    {"g": "联系方式", "k": "address", "label": "通讯地址", "req": 1, "secret": 1, "area": 1},
    {"g": "联系方式", "k": "zipcode", "label": "邮政编码", "secret": 1},
    {"g": "联系方式", "k": "residence", "label": "居住地", "secret": 1, "hint": "与笔试地点无关"},
    {"g": "联系方式", "k": "emergency_name", "label": "紧急联系人"},
    {"g": "联系方式", "k": "emergency_phone", "label": "紧急联系人电话", "secret": 1},

    {"g": "学历学位", "k": "school", "label": "毕业学校", "req": 1, "hint": "最高学历毕业院校全称"},
    {"g": "学历学位", "k": "grad_time", "label": "毕业时间", "req": 1, "hint": "2027-06"},
    {"g": "学历学位", "k": "education", "label": "学历", "req": 1,
     "sel": ["大专", "本科", "硕士研究生", "博士研究生"]},
    {"g": "学历学位", "k": "degree", "label": "学位", "req": 1,
     "sel": ["无", "学士", "硕士", "博士"]},
    {"g": "学历学位", "k": "study_mode", "label": "学习形式",
     "sel": ["普通全日制", "非全日制", "成人教育", "自学考试", "网络教育", "境外院校"]},
    {"g": "学历学位", "k": "school_type", "label": "毕业院校类型",
     "sel": ["985 / 211 / 双一流", "普通高校", "境外院校", "科研院所", "党校"]},
    {"g": "学历学位", "k": "fresh_grad", "label": "是否应届毕业生", "sel": ["是", "否", "2027 届应届"]},

    # 报名系统「学历学位」下面这 9 格是三级联动：门类 → 类别 → 专业（+ 代码/名称）。
    # 本科那几格选完「所学专业」会自动带出门类/分类/代码/名称（前端 regCellCommit 里做）。
    {"g": "专业门类", "k": "grad_major_cat", "label": "硕士专业门类", "sel": _GRAD_CAT_OPTS,
     "hint": "报名系统写「硕士研究生专业门类」，如 08 工学"},
    {"g": "专业门类", "k": "grad_major_cls", "label": "硕士专业类别", "sel": _GRAD_OPTS,
     "hint": "一级学科 / 专业学位类别，如 0810 信息与通信工程"},
    {"g": "专业门类", "k": "grad_major_code", "label": "硕士专业代码",
     "hint": "报名系统填的是二级学科代码，如 081000（不是一级学科的 0810）"},
    {"g": "专业门类", "k": "major", "label": "硕士专业名称", "req": 1,
     "hint": "报名系统里叫「硕士研究生专业名称」，填毕业证上的全称"},
    {"g": "专业门类", "k": "ug_major_cat", "label": "本科专业门类", "sel": _CAT_OPTS},
    {"g": "专业门类", "k": "ug_major_cls", "label": "本科专业分类", "sel": _CLS_OPTS},
    {"g": "专业门类", "k": "ug_major", "label": "本科所学专业", "sel": _MAJ_OPTS,
     "hint": "选完自动带出门类 / 分类 / 代码 / 名称，可以再手改"},
    {"g": "专业门类", "k": "ug_major_code", "label": "本科专业代码"},
    {"g": "专业门类", "k": "ug_major_name", "label": "本科专业名称"},

    {"g": "工作经历", "k": "exam_type", "label": "考生类别", "req": 1,
     "sel": ["应届毕业生", "事业单位人员", "机关工作人员", "国有企业人员",
             "民营企、外资企等其他经济组织社会人员", "自由职业者", "待业人员", "其他"]},
    {"g": "工作经历", "k": "work_unit", "label": "工作单位"},
    {"g": "工作经历", "k": "work_start", "label": "参加工作时间", "hint": "2020-07"},
    {"g": "工作经历", "k": "grassroots", "label": "基层工作年限", "hint": "如「2 年」"},
    {"g": "工作经历", "k": "service_project", "label": "服务基层项目",
     "sel": ["无", "大学生村官", "三支一扶", "西部计划", "特岗教师"]},
    {"g": "工作经历", "k": "archive_place", "label": "档案所在地", "secret": 1},
    {"g": "工作经历", "k": "cert", "label": "职业资格证书", "area": 1},
    {"g": "工作经历", "k": "foreign_lang", "label": "外语水平", "hint": "如「CET-6 452」"},
    {"g": "工作经历", "k": "computer_level", "label": "计算机水平"},
    {"g": "工作经历", "k": "exam_site", "label": "笔试考点城市"},
    {"g": "工作经历", "k": "remark", "label": "备注", "area": 1},
]

FIELD_KEYS = [f["k"] for f in FIELDS]


# ---------------------------------------------------------------- DPAPI

class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data):
    buf = ctypes.create_string_buffer(data, len(data))
    return _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(data, unprotect=False):
    """→ bytes。绑定当前 Windows 用户与机器；失败抛 RuntimeError（绝不回退明文）。"""
    if os.name != "nt":
        raise RuntimeError("报名信息加密依赖 Windows DPAPI，非 Windows 环境不支持")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    blob_in, _keep = _blob(data)
    blob_out = _DATA_BLOB()
    if unprotect:
        fn = crypt32.CryptUnprotectData
        args = [ctypes.byref(blob_in), None, None, None, None,
                CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out)]
    else:
        fn = crypt32.CryptProtectData
        args = [ctypes.byref(blob_in), None, None, None, None,
                CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out)]
    fn.argtypes = [ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                   ctypes.POINTER(_DATA_BLOB)]
    fn.restype = wintypes.BOOL
    if not fn(*args):
        raise RuntimeError("DPAPI %s 失败（错误码 %s）"
                           % ("解密" if unprotect else "加密", ctypes.get_last_error()))
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


# ---------------------------------------------------------------- 读写

def _empty():
    return {k: "" for k in FIELD_KEYS}


def load():
    """→ {ok, fields, values, updated, encrypted}。文件不存在时回空表单（不算错误）。"""
    out = {"ok": True, "fields": FIELDS, "values": _empty(), "updated": "",
           "encrypted": False}
    if not os.path.exists(STORE_PATH):
        return out
    try:
        raw = json.load(open(STORE_PATH, encoding="utf-8"))
    except (OSError, ValueError) as e:
        out["ok"] = False
        out["detail"] = "报名信息文件读取失败：%s" % e
        return out
    cipher = raw.get("cipher") or ""
    if not cipher.startswith("dpapi:"):
        out["ok"] = False
        out["detail"] = "报名信息文件格式不认识（缺 dpapi 密文）"
        return out
    try:
        plain = _dpapi(base64.b64decode(cipher[6:]), unprotect=True)
        data = json.loads(plain.decode("utf-8"))
    except Exception as e:                                  # noqa: BLE001
        out["ok"] = False
        out["detail"] = "解密失败（换过 Windows 账户或机器？）：%s" % e
        return out
    vals = _empty()
    for k, v in (data.get("values") or {}).items():
        if k in vals:
            vals[k] = "" if v is None else str(v)
    out.update({"values": vals, "updated": raw.get("updated") or "", "encrypted": True})
    return out


def save(values):
    """values 只收 FIELD_KEYS 里的键，其余丢掉（避免把乱七八糟的东西塞进密文）。"""
    vals = _empty()
    for k in FIELD_KEYS:
        v = values.get(k)
        vals[k] = "" if v is None else str(v).strip()
    plain = json.dumps({"values": vals}, ensure_ascii=False).encode("utf-8")
    blob = base64.b64encode(_dpapi(plain)).decode("ascii")
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = STORE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        json.dump({"v": 1, "updated": stamp, "cipher": "dpapi:" + blob},
                  f, ensure_ascii=False)
    os.replace(tmp, STORE_PATH)
    filled = sum(1 for v in vals.values() if v)
    return {"ok": True, "updated": stamp, "filled": filled, "total": len(FIELD_KEYS),
            "values": vals}
