# -*- coding: utf-8 -*-
"""
选岗匹配引擎：硬条件过滤（一票否决）+ 表内可算维度打分。

v2 变更：**专业匹配升级为三级**，修复 v1 漏检 ~80% 的问题。
  ① exact    用户专业名直接出现在职位专业串里
  ② derived  用户专业名 + 「类」出现在串里（如「财政学」→「财政学类」）
  ③ catalog  用 major_catalog.json 把用户专业向上归集到专业类，再匹配（如「会计学」→「财会审计类」）
  另支持画像里手工指定 major_classes（用户自己确认所属类），优先级最高 —— 这是生产环境应有的做法。

v3 变更：**把 main() 里的管线抽成可复用函数**（normalize_profile / filter_jobs /
  score_jobs / run），供 system/gongkao/server.py 直接 import —— 避免「API 一套逻辑、
  CLI 另一套」的二份实现。CLI 输出保持原样（逐行一致）。

⚠️ 本职位表**只有岗位信息**，没有往年报名人数 / 进面分数线，
   「上岸概率」维度当前无法计算，用「机会指标」代理并明确标注。

用法：
    python tools/match_positions.py [画像json] [topN]
"""
import json
import os
import re
import sys
from collections import Counter

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
IMPORT_DIR = os.path.join(ROOT, "data", "gongkao", "import")

EDU_RANK = {"大专": 0, "本科": 1, "硕士研究生": 2, "博士研究生": 3}

# 「参照公务员法管理」岗位（参公）一律不进池子 —— 编制挂事业单位、只是按公务员法管理，
# 和行政编制不是一回事。各省表的标记位置完全不统一，先按下面这套规则统一判：
#   国考/北京/天津 写在 org_type（「参照公务员法管理事业单位」「参照管理单位」）
#   山东           写在 org_type，值是「参公人员」
#   江苏           只有一个职位名后缀「（参照管理）」，org_type 是空的
#   浙江           只写在「其他条件 / 备注」正文里（「参照公务员法管理。」）
# ⚠️ 正文里只认「参照…管理」，不认裸「参公」：国考民航新疆管理局的备注写着
#   「编制是否为非参公事业编制」，那是在让你填表说明，不是岗位性质 —— 认了会误杀。
_CG_NAME_KEYS = ("org_type", "dept_name", "position_name", "sheet", "agency")
_CG_NAME_TOKENS = ("参照公务员法管理", "参照管理", "参公")
_CG_TEXT_KEYS = ("other_cond", "remark")
_CG_TEXT_TOKENS = ("参照公务员法管理", "参照管理")


def is_cangong(job):
    """True = 参照公务员法管理岗位，按用户要求整表剔除。"""
    for k in _CG_NAME_KEYS:
        v = job.get(k)
        if isinstance(v, str) and any(t in v for t in _CG_NAME_TOKENS):
            return True
    for k in _CG_TEXT_KEYS:
        v = job.get(k)
        if isinstance(v, str) and any(t in v for t in _CG_TEXT_TOKENS) and "不参照" not in v:
            return True
    return False


EDU_RULE = {
    "大专及以上": lambda r: r >= 0,
    "仅限大专": lambda r: r == 0,
    "大专或本科": lambda r: r in (0, 1),
    "本科及以上": lambda r: r >= 1,
    "仅限本科": lambda r: r == 1,
    "本科或硕士研究生": lambda r: r in (1, 2),
    "硕士研究生及以上": lambda r: r >= 2,
    "仅限硕士研究生": lambda r: r == 2,
    "仅限博士研究生": lambda r: r == 3,
}
DEG_RANK = {"无": 0, "学士": 1, "硕士": 2, "博士": 3}
CN_NUM = {"无限制": 0, "一年": 1, "二年": 2, "三年": 3, "四年": 4, "五年以上": 5}

# 省考写法归一化。国考用「本科及以上」这类规范说法，省考各写各的：
#   山东/天津「大学本科以上」、山东「研究生」、江苏「本科及以上」、浙江「硕士研究生及以上」。
# 不归一化的话 EDU_RULE 查不到 → edu_allowed 走「未识别，放行」→ 博士岗也会算成可报。
def norm_edu_req(req):
    t = (req or "").strip()
    if not t:
        return ""
    if t in EDU_RULE:
        return t
    if "不限" in t:
        return "不限"
    if "博士" in t and "硕士" not in t and "研究生" not in t:
        return "仅限博士研究生"
    if "硕士" in t or ("研究生" in t and "博士" not in t):
        return "硕士研究生及以上"
    if "本科" in t or "学士" in t:
        if "仅" in t and "以上" not in t and "及以上" not in t:
            return "仅限本科"
        return "本科及以上"
    if "大专" in t or "专科" in t:
        if "仅" in t and "以上" not in t and "及以上" not in t:
            return "仅限大专"
        return "大专及以上"
    return ""


def norm_deg_req(req):
    """「学士以上 / 硕士及以上 / 与最高学历相对应的学位」→ DEG_RANK 的键。"""
    t = (req or "").strip()
    if not t:
        return "无"
    if t in DEG_RANK:
        return t
    if "不限" in t or "无要求" in t:
        return "无"
    for k in ("博士", "硕士", "学士"):
        if k in t:
            return k
    return "无"

_CATALOG = None
_JOBS_CACHE = None
_DROP_STAT = {"raw": 0, "cangong": 0}


def catalog():
    global _CATALOG
    if _CATALOG is None:
        _CATALOG = json.load(open(os.path.join(IMPORT_DIR, "major_catalog.json"), encoding="utf-8"))
    return _CATALOG


def jobs_path():
    return os.path.join(IMPORT_DIR, "positions.jsonl")


def load_jobs(path=None, force=False):
    """读岗位池并缓存（19,426 行 JSONL ≈ 27MB，重复解析很浪费；参公岗在这一步剔掉）。

    参公岗位在**读入时**就剔掉，而不是各页面各写一遍过滤 —— 匹配、浏览、
    岗位池计数、导出、性价比引擎全走这个函数，改一处就全一致。
    """
    global _JOBS_CACHE
    path = path or jobs_path()
    if force or _JOBS_CACHE is None:
        raw = []
        with open(path, encoding="utf-8") as f:
            raw = [json.loads(l) for l in f if l.strip()]
        kept = [j for j in raw if not is_cangong(j)]
        _DROP_STAT["raw"] = len(raw)
        _DROP_STAT["cangong"] = len(raw) - len(kept)
        _JOBS_CACHE = kept
    return _JOBS_CACHE


def drop_stat():
    """(原始条数, 剔除的参公条数)，给页面说明「为什么岗位数变少了」用。"""
    if _JOBS_CACHE is None:
        load_jobs()
    return dict(_DROP_STAT)


# ── 专业匹配（四级） ────────────────────────────────────────────────────
# ④ category 是 2026-11-14 补的：**职位表里有大量按「门类」招录的岗位**，
#   比如北京「本科：理学（07），工学（08）／研究生：理学（07），工学（08）」。
#   目录映射只到「专业类」（电子信息类、计算机类…），没有门类这一级，
#   于是工学硕士报「工学（08）」也被判成专业不符 —— 整门类的岗位全漏。
MAJOR_CATEGORY_CODE = {
    "哲学": "01", "经济学": "02", "法学": "03", "教育学": "04", "文学": "05",
    "历史学": "06", "理学": "07", "工学": "08", "农学": "09", "医学": "10",
    "军事学": "11", "管理学": "12", "艺术学": "13",
}
_CATEGORY_NAME = {v: k for k, v in MAJOR_CATEGORY_CODE.items()}


# ── 权威专业索引（教育部 2024 本科专业目录，816 个专业 / 93 个专业类）──────
# 由 tools/build_major_index.py 从教育部 PDF 解析生成。有了「专业名 → 专业类 → 门类」，
# 专业名可以**精确命中**，不必靠子串猜 —— 子串的经典误伤是「法学」⊂「书法学」，
# 会让法学考生归到美术学类、进而把艺术学门类岗位判成符合。
_MAJOR_INDEX = None
_MAJOR_INDEX_PATH = os.path.join(IMPORT_DIR, "major_index.json")


def major_index():
    """{majors: 专业名→归属, classes: 类名→{cat, majors}}；文件缺失时返回空表（退化到子串匹配）。"""
    global _MAJOR_INDEX
    if _MAJOR_INDEX is None:
        try:
            with open(_MAJOR_INDEX_PATH, encoding="utf-8") as fh:
                _MAJOR_INDEX = json.load(fh)
        except (OSError, ValueError):
            _MAJOR_INDEX = {"majors": {}, "classes": {}}
    return _MAJOR_INDEX


def _kw_hit(a, b):
    """双向子串匹配，较短者长度须 ≥ 2（防单字噪声）。

    额外拦一类误伤：**短词是长词的尾部且以「学」结尾**（「法学」⊂「书法学」、
    「心理学」⊂「应用心理学」）。两个都是完整专业名时，只是尾巴撞了，不是同义。
    反过来「会计」⊂「会计学」（短词在前）是正常的简写补全，不受影响。
    """
    if len(a) < 2 or len(b) < 2:
        return False
    if a in b:
        return not (a.endswith("学") and b.endswith(a) and len(b) > len(a))
    if b in a:
        return not (b.endswith("学") and a.endswith(b) and len(a) > len(b))
    return False


def _name_in_text(name, text):
    """专业名是否真的作为一个独立专业名出现在职位专业串里。

    不能简单要求「前后都不是汉字」——职位串正常写法是「普通高等学校法学专业」
    「、信息与通信工程一级学科」，前后全是汉字，一刀切会把大片岗位漏掉。
    真正的误伤只有一种：**它其实是另一个专业名的尾巴**（「法学」⊂「书法学」、
    「心理学」⊂「应用心理学」）。所以拿权威目录反查：把 name 前面的 1~4 个汉字
    拼上，如果整体是目录里的另一个专业名，就认定是撞尾、跳过这次出现。
    """
    if not name or not text:
        return False
    idx = major_index().get("majors") or {}
    start = 0
    while True:
        k = text.find(name, start)
        if k < 0:
            return False
        collide = False
        for n in range(1, 5):
            s = k - n
            if s < 0:
                break
            pre = text[s:k]
            if any(not ('\u4e00' <= ch <= '\u9fa5') for ch in pre):
                break
            if (pre + name) in idx:
                collide = True
                break
        if not collide:
            return True
        start = k + 1


def resolve_user_categories(profile, user_classes):
    """用户 → 门类集合 {两位码: 依据}。四条依据，越靠前越硬：
    ① 画像里的学科代码（0810 → 08 工学）
    ② 权威索引里该专业类所属门类（法学类 → 03）
    ③ 命中的类名本身就是「工学门类」这类自动回退类
    ④ 命中的专业类属于 catalog.categories[「工学门类」] 的成员
    """
    codes = {}
    for c in profile.get("major_codes") or []:
        c = str(c).strip()
        if len(c) >= 2 and c[:2] in _CATEGORY_NAME:
            codes.setdefault(c[:2], "学科代码 %s" % c)
    cls_meta = major_index().get("classes") or {}
    for cname in user_classes:
        m = cls_meta.get(cname)
        if m and m.get("cat"):
            codes.setdefault(m["cat"], "专业类「%s」∈ %s" % (cname, m.get("cat_name") or m["cat"]))
    # 研究生目录：学科名 → 门类（本科目录里查不到的硕士专业走这条）
    grad_meta = major_index().get("grad") or {}
    for um in profile.get("major_names") or []:
        g = grad_meta.get(str(um).strip())
        if g and g.get("cat"):
            codes.setdefault(g["cat"], "研究生学科 %s %s" % (g["code"], um))
    cats = catalog().get("categories") or {}
    for cname in user_classes:
        for cat_name, members in cats.items():
            if cname != cat_name and cname not in members:
                continue
            num = MAJOR_CATEGORY_CODE.get(cat_name.replace("门类", ""))
            if num:
                codes.setdefault(num, "命中类「%s」⊂ %s" % (cname, cat_name))
    return codes


def job_category_codes(t):
    """职位专业串里出现的**门类**代码集合。

    只认「（07）」「（08）」这种括号里的两位数字 —— 四位的是专业类代码
    （公共管理类（1204）），六位的是专业代码，都不能算门类，否则一串都命中。
    「工学门类 / 理学类」这种带限定词的字面写法作为兜底，并加左边界：
    不然「管理学类」里包含「理学类」，「管理学门类」里包含「理学门类」。
    """
    out = set()
    for m in re.finditer(r'[（(]\s*(0\d|1[0-3])\s*[)）]', t):
        out.add(m.group(1))
    for name, num in MAJOR_CATEGORY_CODE.items():
        if re.search(r'(?<![\u4e00-\u9fa5])' + name + r'(门类|类)', t):
            out.add(num)
    return out


def resolve_user_classes(user_majors):
    """用户专业 → 命中的「专业类」集合，附带命中证据。

    三条路，越靠前越硬：
      ① **本科目录精确命中**（「法学」→ 法学类）—— 命中就不再拿它去做子串，
         从根上避免「法学」被归到「美术学类」这种尾部撞车。
      ② **研究生目录精确命中**（「信息与通信工程」→ 0810）——研究生一级学科没有
         「专业类」，就把学科名本身当命中项，职位串写「信息与通信工程一级学科」能对上。
      ③ 关键词子串兜底：只给**两边目录都没有**的名字用（国考自定义类、简写「会计」）。
    """
    hit = {}
    idx = major_index()
    official = idx.get("majors") or {}
    grad = idx.get("grad") or {}
    for um in user_majors:
        m = official.get(um)
        if m:
            hit.setdefault(m["cls"], {"kw": m["code"], "major": um,
                                      "confidence": "official", "cat": m.get("cat_name")})
    for um in user_majors:
        g = grad.get(um)
        if g:
            hit.setdefault(um, {"kw": "%s（%s 一级学科/专业学位）" % (g["code"], g["cat_name"]),
                                "major": um, "confidence": "grad", "cat": g.get("cat_name")})
    for um in user_majors:
        # 只有**本科目录**精确命中才短路子串（「法学」不该再猜出「美术学类」）；
        # 研究生学科名命中后还要继续找本科类 —— 「信息与通信工程」也得算电子信息类。
        if um in official:
            continue
        for cname, meta in catalog()["classes"].items():
            for kw in meta.get("keywords", []):
                if _kw_hit(um, kw):
                    hit.setdefault(cname, {"kw": kw, "major": um,
                                           "confidence": meta.get("confidence", "auto")})
    return hit


def major_allowed(profile, job_major, user_classes, user_cats=None):
    """返回 (是否通过, 层级, 理由)。"""
    t = (job_major or "").strip()
    if not t or "不限" in t:
        return True, "exact", "专业不限"

    user_majors = profile.get("major_names", [])

    # ① 精确：专业名直接出现（要独立词，别让「法学」命中「书法学」）
    for um in user_majors:
        if um and _name_in_text(um, t):
            return True, "exact", "串中直接含「%s」" % um

    # ② 派生：专业名 + 类
    for um in user_majors:
        if um and (um + "类") in t:
            return True, "derived", "「%s类」命中" % um

    # ③ 目录映射：用户所属专业类出现在串中（同样要独立词：「管理学类」里的「理学类」不算）
    for cname, ev in user_classes.items():
        if _name_in_text(cname, t):
            return True, "catalog", "命中类「%s」（你的「%s」≈ 关键词「%s」）" % (
                cname, ev["major"], ev["kw"])

    # ④ 门类：岗位按「工学（08）」这类一级门类招录（热路径由调用方预先算好传入）
    if user_cats is None:
        user_cats = resolve_user_categories(profile, user_classes)
    if user_cats:
        jcats = job_category_codes(t)
        for num, ev in user_cats.items():
            if num in jcats:
                return True, "category", "命中门类「%s（%s）」（%s）" % (
                    _CATEGORY_NAME.get(num, "?"), num, ev)

    return False, "none", "未命中任何专业 / 专业类 / 门类"


# ── 其余硬条件 ──────────────────────────────────────────────────────────
def edu_allowed(user_edu, req):
    raw = (req or "").strip()
    if not raw or "不限" in raw:
        return True, "学历不限"
    key = norm_edu_req(raw)
    fn = EDU_RULE.get(key)
    if fn is None:
        return True, "学历要求「%s」未识别，放行" % raw
    note = "学历要求「%s」" % raw
    if key != raw:
        note += "（按「%s」判定）" % key
    return fn(EDU_RANK[user_edu]), note


def deg_allowed(user_deg, req):
    t = (req or "").strip()
    if not t or t == "无要求" or "不限" in t:
        return True, t or "学位不限"
    if t == "与最高学历相对应的学位":
        return DEG_RANK.get(user_deg, 0) >= 1, t
    key = norm_deg_req(t)
    return DEG_RANK.get(user_deg, 0) >= DEG_RANK.get(key, 0), t


def political_allowed(user_pol, req):
    t = req.strip()
    if t == "不限":
        return True, t
    if t == "中共党员":
        return user_pol in ("中共党员", "中共预备党员"), t
    if t == "中共党员或共青团员":
        return user_pol in ("中共党员", "中共预备党员", "共青团员"), t
    return True, t


# 「适合男性 / 适合女性」是建议口径，不是硬性限制 —— 只有「限…」「…报考」「男性/女性」这种
# 独占式写法才拦人。江苏把性别写在「其它」列里（男性 2016 岗、女性 1540 岗），
# 山东/天津是单独的性别列且多用「适合…」，两者必须区别对待。
_HARD_MALE = ("男", "男性", "限男性", "仅限男性", "男性报考")
_HARD_FEMALE = ("女", "女性", "限女性", "仅限女性", "女性报考")


def gender_need(job):
    """→ "男" / "女" / ""（不限制或只是「适合…」）"""
    blob = "，".join(str(job.get(k) or "") for k in ("gender_req", "other_cond", "remark"))
    for tok in re.split(r"[，,；;、\s]+", blob):
        if not tok:
            continue
        if tok in _HARD_MALE or "限男性" in tok or "仅限男性" in tok:
            return "男"
        if tok in _HARD_FEMALE or "限女性" in tok or "仅限女性" in tok:
            return "女"
    return ""


def gender_allowed(user_gender, job):
    need = gender_need(job)
    if not need or not user_gender:
        return True, need
    return user_gender == need, need


_CN_DIGIT = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
            "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def parse_grassroots(req):
    """基层年限要求 → (需要年数, 是否限应届)。认不出来返回 (None, False)。

    国考取值是规范化的「无限制 / 一年 / 二年 / 五年以上」；
    省考（京考等）写的是「两年以上（含两年）」「2027应届毕业生」—— 同一列两种口径，
    不解析就会把「限应届」的 1000+ 个岗位当成人人能报（真实翻车点）。
    """
    t = (req or "").strip()
    if not t:
        return 0, False
    if "应届" in t:
        return None, True
    if t in CN_NUM:
        return CN_NUM[t], False
    if "不限" in t or t == "无":
        return 0, False
    m = re.search(r"([一二两三四五六七八九十]+|\d+)\s*年", t)
    if not m:
        return None, False
    raw = m.group(1)
    if raw.isdigit():
        return int(raw), False
    if raw in _CN_DIGIT:
        return _CN_DIGIT[raw], False
    if len(raw) > 1:                      # 「十一」「二十」这类
        tens = _CN_DIGIT.get(raw[0], 0)
        ones = _CN_DIGIT.get(raw[-1], 0)
        return tens * 10 + ones, False
    return None, False


def grassroots_allowed(user_years, req):
    need, fresh_only = parse_grassroots(req)
    if fresh_only:
        return True, "限应届毕业生（结构化列写成「%s」）" % req.strip()
    if need is None:
        return True, "基层年限要求「%s」未识别，放行" % req
    return user_years >= need, "基层年限要求 %d 年" % need


def service_allowed(user_projects, req):
    t = req.strip()
    if t == "无限制" or not t:
        return True, t
    for up in user_projects:
        if up and up in t:
            return True, "命中项目经历「%s」" % up
    return False, "要求项目经历：%s" % t[:40]


# ── 打分（表内可算维度） ────────────────────────────────────────────────
def score_city(job, p):
    wc = job.get("work_city", "")
    for i, c in enumerate(p.get("preferred_cities", [])):
        if c and c in wc:
            return max(60, 100 - i * 5), "工作地点 %s · 命中意向城市第 %d 优先" % (wc, i + 1)
    for prov in p.get("preferred_provinces", []):
        if prov and prov in wc:
            return 75, "工作地点 %s · 属意向省份" % wc
    return 40, "工作地点 %s · 不在意向范围" % wc


def score_chance(job):
    hc = int(job["headcount"]) if str(job.get("headcount", "")).isdigit() else 1
    ratio = str(job.get("interview_ratio", "3:1"))
    try:
        r = int(ratio.split(":")[0])
    except (ValueError, IndexError):
        r = 3
    return min(hc, 10) / 10 * 60 + min(r, 8) / 8 * 40, \
        "招录 %d 人 · 进面比例 %s（代理指标，非上岸概率）" % (hc, ratio)


def score_fit(job):
    e = job.get("education", "").strip()
    m = {"仅限硕士研究生": 100, "仅限博士研究生": 100, "仅限本科": 100, "仅限大专": 100,
         "硕士研究生及以上": 85, "本科或硕士研究生": 65, "大专或本科": 65,
         "本科及以上": 50, "大专及以上": 40}
    s = m.get(e, 60)
    note = "学历「%s」· 竞争者范围最窄" % e if e.startswith("仅限") else \
        ("学历「%s」· 竞争面较宽" % e if "及以上" in e else "学历「%s」" % e)
    return s, note


def score_attr(job):
    s, notes = 100, []
    if "特殊专业职位" in job.get("position_attr", ""):
        s -= 30
        notes.append("特殊专业职位")
    if "公安" in job.get("position_attr", ""):
        s -= 20
        notes.append("公安岗（体测/政审更严）")
    if "金融监管" in job.get("position_attr", "") or "证监" in job.get("position_attr", ""):
        notes.append("金融监管/证监专项")
    if "艰苦边远" in job.get("position_dist", ""):
        s -= 25
        notes.append("西部艰苦边远")
    if job.get("prof_test") == "是":
        s -= 10
        notes.append("加试专业能力测试")
    return s, " · ".join(notes) if notes else (job.get("position_attr", "") or "普通")


WEIGHTS = {"city": 35, "chance": 30, "fit": 20, "attr": 15}


def evaluate(job, p):
    parts, total = [], 0.0
    for key, fn in (("city", score_city), ("chance", score_chance),
                    ("fit", score_fit), ("attr", score_attr)):
        sc, why = fn(job, p) if key in ("city",) else fn(job)
        total += sc * WEIGHTS[key] / 100.0
        parts.append({"dim": key, "score": round(sc, 1), "weight": WEIGHTS[key], "why": why})
    return round(total, 1), parts


# ── 可复用管线（v3 新增，供 server.py / 未来 engines/matcher.py 复用） ────

class ProfileError(ValueError):
    """画像缺必填项 / 取值非法。"""


REQUIRED_PROFILE_FIELDS = ("education",)


def normalize_profile(p):
    """校验 + 补默认值。返回补全后的画像（不修改入参）。"""
    if not isinstance(p, dict):
        raise ProfileError("画像必须是 JSON 对象")
    out = dict(p)
    if not out.get("education"):
        raise ProfileError("画像缺少必填项 education（学历）")
    if out["education"] not in EDU_RANK:
        raise ProfileError("学历取值非法：%s（可选 %s）" % (out["education"], "/".join(EDU_RANK)))
    out.setdefault("name", "未命名画像")
    out.setdefault("degree", "无")
    out.setdefault("political", "群众")
    out.setdefault("grassroots_years", 0)
    out.setdefault("major_names", [])
    out.setdefault("major_classes", [])
    out.setdefault("preferred_cities", [])
    out.setdefault("preferred_provinces", [])
    out.setdefault("service_projects", [])
    out.setdefault("attr_blacklist", [])
    out.setdefault("avoid_west_region", False)
    # 去空白项，避免空串被当成「命中一切」
    for k in ("major_names", "preferred_cities", "preferred_provinces",
              "service_projects", "attr_blacklist", "major_classes"):
        out[k] = [str(x).strip() for x in (out.get(k) or []) if str(x).strip()]
    try:
        out["grassroots_years"] = int(out.get("grassroots_years") or 0)
    except (TypeError, ValueError):
        out["grassroots_years"] = 0
    return out


def resolve_classes(p):
    """画像 → 专业类集合（自动归集 ∪ 手工指定）。"""
    uc = resolve_user_classes(p.get("major_names", []))
    for cname in p.get("major_classes", []):
        uc.setdefault(cname, {"kw": "(手工指定)", "major": "-", "confidence": "high"})
    return uc


def filter_jobs(p, jobs, user_classes=None):
    """硬条件过滤。返回 dict(candidates, funnel, reasons, level_stat)。"""
    user_classes = user_classes if user_classes is not None else resolve_classes(p)
    # 门类只跟画像有关，跟岗位无关 → 在 2 万行循环外算一次
    user_cats = resolve_user_categories(p, user_classes)
    funnel, reasons, level_stat = Counter(), Counter(), Counter()
    candidates = []
    for j in jobs:
        funnel["0_全部"] += 1
        ok, lvl, why = major_allowed(p, j.get("major", ""), user_classes, user_cats)
        if not ok:
            reasons["专业不符"] += 1
            continue
        level_stat[lvl] += 1
        funnel["1_专业"] += 1
        ok, _ = edu_allowed(p["education"], j.get("education", ""))
        if not ok:
            reasons["学历不符"] += 1
            continue
        funnel["2_学历"] += 1
        ok, _ = deg_allowed(p.get("degree", "无"), j.get("degree", ""))
        if not ok:
            reasons["学位不符"] += 1
            continue
        funnel["3_学位"] += 1
        ok, _ = political_allowed(p.get("political", "群众"), j.get("political", ""))
        if not ok:
            reasons["政治面貌不符"] += 1
            continue
        funnel["4_政治面貌"] += 1
        ok, _ = grassroots_allowed(p.get("grassroots_years", 0), j.get("grassroots_years", ""))
        if not ok:
            reasons["基层年限不足"] += 1
            continue
        funnel["5_基层年限"] += 1
        # 应届专属岗（省考常见：「基层工作经历最低年限」列直接写「2027应届毕业生」）
        _need, fresh_only = parse_grassroots(j.get("grassroots_years", ""))
        if fresh_only and not p.get("fresh_graduate"):
            reasons["限应届毕业生"] += 1
            continue
        funnel["5b_应届"] += 1
        ok, _ = gender_allowed(p.get("gender", ""), j)
        if not ok:
            reasons["性别不符"] += 1
            continue
        funnel["5c_性别"] += 1
        ok, _ = service_allowed(p.get("service_projects", []), j.get("service_project", ""))
        if not ok:
            reasons["服务基层项目不符"] += 1
            continue
        funnel["6_服务项目"] += 1
        if j.get("position_attr") in p.get("attr_blacklist", []):
            reasons["职位属性被排除"] += 1
            continue
        if p.get("avoid_west_region") and "艰苦边远" in j.get("position_dist", ""):
            reasons["西部艰苦边远被排除"] += 1
            continue
        candidates.append(j)
    return {"candidates": candidates, "funnel": funnel,
            "reasons": reasons, "level_stat": level_stat}


def score_jobs(p, candidates, topn=None):
    """打分并按总分降序。返回 [(total, job, parts), ...]。"""
    scored = []
    for j in candidates:
        t, parts = evaluate(j, p)
        scored.append((t, j, parts))
    scored.sort(key=lambda x: -x[0])
    return scored[:topn] if topn else scored


JOB_FIELDS = ("uid", "dept_code", "dept_name", "agency", "org_type", "job_code",
              "position_name", "position_attr", "position_dist", "position_desc",
              "org_level", "exam_category", "headcount", "major", "education", "degree",
              "political", "grassroots_years", "service_project", "prof_test",
              "interview_ratio", "work_city", "hukou_city", "remark", "exam_id", "sheet",
              # 省考（京考等）额外字段：省份 / 原始层级 / 区 / 其它条件 / 咨询电话
              "prov", "prov_name", "level_raw", "district", "other_cond", "phone1",
              "dept_website",
              # 表格视图要能追到源文件与逐条硬条件，卡片用不到但别裁掉
              "src_file", "gender_req", "city_hint")


def job_view(job, level=None, why=None, total=None, parts=None):
    """岗位 → 前端友好的精简 JSON。"""
    view = {k: job.get(k, "") for k in JOB_FIELDS}
    try:
        view["headcount"] = int(job.get("headcount") or 0)
    except (TypeError, ValueError):
        view["headcount"] = 0
    if level is not None:
        view["match_level"] = level
        view["match_why"] = why
    if total is not None:
        view["total"] = total
        view["parts"] = parts or []
    return view


def run(profile, jobs=None, topn=20):
    """选岗全流程：规范化画像 → 硬过滤 → 打分。返回结构化结果（可直接 JSON 化）。"""
    p = normalize_profile(profile)
    jobs = jobs if jobs is not None else load_jobs()
    user_classes = resolve_classes(p)
    f = filter_jobs(p, jobs, user_classes)
    candidates = f["candidates"]
    # 注意：先对**全部候选**打分算统计量（均分/最高分），再截取 Top-N。
    # 若先截断再算平均，均分会变成「Top-N 的均分」—— 这是个真实的回归，别改回去。
    scored_all = score_jobs(p, candidates)

    top = []
    for total, j, parts in scored_all[:topn]:
        _, lvl, why = major_allowed(p, j.get("major", ""), user_classes)
        top.append(job_view(j, lvl, why, total, parts))

    avg = round(sum(s[0] for s in scored_all) / len(scored_all), 1) if scored_all else 0.0
    ct = catalog()
    total_lvl = sum(f["level_stat"].values()) or 1
    return {
        "ok": True,
        "profile": p,
        "topn": topn,
        "classes": [{"name": k, "kw": v["kw"], "major": v["major"],
                     "confidence": v["confidence"]} for k, v in user_classes.items()],
        "pool": {
            "total": len(jobs),
            "raw_total": drop_stat()["raw"],
            "cangong": drop_stat()["cangong"],
            "exam_id": jobs[0].get("exam_id") if jobs else "",
            "catalog_classes": ct["class_count"],
            "catalog_coverage_pct": ct["stats"]["manual_coverage_pct"],
        },
        "funnel": [{"step": k.split("_", 1)[1], "count": v} for k, v in sorted(f["funnel"].items())],
        "levels": [{"level": lvl, "label": label, "count": f["level_stat"].get(lvl, 0),
                    "pct": round(100 * f["level_stat"].get(lvl, 0) / total_lvl, 1)}
                   for lvl, label in (("exact", "① 精确命中专业名"),
                                      ("derived", "② 专业名 + 类 派生"),
                                      ("catalog", "③ 专业目录归集到类"),
                                      ("category", "④ 归集到一级门类"))],
        "reasons": [{"reason": k, "count": v} for k, v in f["reasons"].most_common()],
        "candidate_count": len(candidates),
        "avg_score": avg,
        "max_score": scored_all[0][0] if scored_all else 0.0,
        "top": top,
    }


def main():
    profile_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(IMPORT_DIR, "profile.sample.json")
    topn = int(sys.argv[2]) if len(sys.argv) > 2 else 20
    raw = json.load(open(profile_path, encoding="utf-8"))
    jobs = load_jobs()

    res = run(raw, jobs, topn)
    p = res["profile"]
    ct = catalog()
    user_classes = {c["name"]: c for c in res["classes"]}

    print("=" * 86)
    print("画像：%s" % p.get("name", "-"))
    print("  学历 %s / 学位 %s / 政治面貌 %s / 基层 %s 年" % (
        p.get("education"), p.get("degree"), p.get("political"), p.get("grassroots_years")))
    print("  专业 %s" % "、".join(p.get("major_names", [])))
    print("  → 归集到 %d 个专业类：%s" % (
        len(user_classes), "、".join(list(user_classes)[:10]) + ("…" if len(user_classes) > 10 else "")))
    print("  意向城市 %s" % "、".join(p.get("preferred_cities", [])))
    print("岗位池：%d 个（%s）｜ 专业目录：%d 类（覆盖实测引用 %.2f%%）" % (
        res["pool"]["total"], res["pool"]["exam_id"], ct["class_count"],
        ct["stats"]["manual_coverage_pct"]))
    print("=" * 86)

    print("\n【硬条件过滤漏斗】")
    prev = 0
    for row in res["funnel"]:
        v = row["count"]
        print("  %-12s %6d%s" % (row["step"], v, "" if prev == 0 else "  ↓ 淘汰 %d" % (prev - v)))
        prev = v
    print("  " + "-" * 38)
    print("  最终可报      %6d" % res["candidate_count"])

    print("\n【专业匹配层级】（v2 新增，修复漏检）")
    for row in res["levels"]:
        print("  %-18s %6d  (%5.1f%%)" % (row["label"], row["count"], row["pct"]))

    if res["reasons"]:
        print("\n【淘汰原因】")
        for row in res["reasons"]:
            print("  %-18s %6d" % (row["reason"], row["count"]))

    if not res["top"]:
        print("\n⚠️ 无岗位通过硬条件过滤。")
        return

    print("\n【Top %d 推荐】候选 %d 个 · 均分 %.1f · 最高 %.1f" % (
        res["topn"], res["candidate_count"], res["avg_score"], res["max_score"]))
    for rank, j in enumerate(res["top"], 1):
        print("\n%2d. [%.1f] %s ｜ %s" % (rank, j["total"], j["dept_name"], j["position_name"]))
        print("    %s ｜ %s · %s ｜ 招 %d 人 ｜ %s" % (
            j["job_code"], j["org_level"], j["position_attr"], j["headcount"], j["work_city"]))
        print("    专业: %s" % (j["major"][:66] + ("…" if len(j["major"]) > 66 else "")))
        print("    专业匹配依据: [%s] %s" % (j["match_level"], j["match_why"]))
        for pt in j["parts"]:
            print("      · %-6s %5.1f/%d  %s" % (pt["dim"], pt["score"], pt["weight"], pt["why"]))


if __name__ == "__main__":
    main()
