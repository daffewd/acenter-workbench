# -*- coding: utf-8 -*-
"""岗位所属单位的四类洞察：财政水平 / 人员编制 / 入职职级 / 预计退休职级。

设计原则：
- 只用职位表已有字段 + 公开法规推导，**不编造**单位预算数或编制数；
- 每个结论都带「依据」和「原始链接」，方便用户自行复核；
- 预测项明确标注「预测」，不当作承诺。
"""
import re

LINKS = {
    "mof_central": ("中央预决算公开平台",
                    "https://www.mof.gov.cn/zyyjsgkpt/index_5564.html"),
    "mof_dept": ("中央部门预算",
                 "https://www.mof.gov.cn/zyyjsgkpt/zybmyjs/bmys/index_3.html"),
    "mof_prov": ("省级预决算公开专栏",
                 "https://yss.mof.gov.cn/zhuantilanmu/sjyjsgkzl/"),
    "scopsr": ("中国机构编制网·三定规定",
               "https://www.scopsr.gov.cn/jgbzdt/gg/"),
    "exam": ("2027 国考招考简章",
             "http://bm.scs.gov.cn/pp/gkweb/core/web/ui/business/download/gkdownloads.html"),
    "entry": ("《新录用公务员任职定级规定》（2019 修订）",
              "http://www.bzzzb.gov.cn/contents/367/29545.html"),
    "parallel": ("《公务员职务与职级并行规定》",
                 "https://www.gov.cn/zhengce/2019-03/27/content_5377422.htm"),
    "category": ("《专业技术类 / 行政执法类公务员管理规定》",
                 "https://www.gov.cn/zhengce/202309/content_6903978.htm"),
    "police": ("《公安机关组织管理条例》",
               "https://www.gov.cn/zwgk/2006-11/24/content_452983.htm"),
}

# 城市财力档位：按公开的一般公共预算收入量级粗分，只用于横向比较
TIER1_CITIES = (
    "北京", "上海", "深圳", "广州", "南京", "苏州", "杭州", "宁波", "天津",
    "厦门", "青岛", "无锡", "佛山", "东莞", "珠海", "成都", "武汉", "长沙",
    "郑州", "济南", "西安", "合肥", "福州", "泉州", "南通", "常州",
)
CAPITAL_CITIES = (
    "石家庄", "太原", "沈阳", "长春", "哈尔滨", "南昌", "南宁", "海口",
    "贵阳", "昆明", "拉萨", "兰州", "西宁", "银川", "乌鲁木齐", "呼和浩特",
    "大连",
)

CATEGORY_NAME = {"综合": "综合管理类", "执法": "行政执法类",
                 "专业": "专业技术类", "警察": "公安警员职务序列"}

LADDERS = {
    "综合": ["二级科员", "一级科员", "四级主任科员", "三级主任科员",
             "二级主任科员", "一级主任科员", "四级调研员", "三级调研员",
             "二级调研员", "一级调研员", "二级巡视员", "一级巡视员"],
    "执法": ["二级行政执法员", "一级行政执法员", "四级主办", "三级主办",
             "二级主办", "一级主办", "四级高级主办", "三级高级主办",
             "二级高级主办", "一级高级主办", "督办"],
    "专业": ["专业技术员", "四级主管", "三级主管", "二级主管", "一级主管",
             "四级高级主管", "三级高级主管", "二级高级主管", "一级高级主管",
             "二级总监", "一级总监"],
    "警察": ["三级警员", "二级警员", "一级警员", "四级警长", "三级警长",
             "二级警长", "一级警长", "四级高级警长", "三级高级警长",
             "二级高级警长", "一级高级警长"],
}

ENTRY = {
    "博士": {"综合": "二级主任科员", "执法": "二级主办", "专业": "二级主管",
             "警察": "三级警长"},
    "硕士": {"综合": "四级主任科员", "执法": "四级主办", "专业": "四级主管",
             "警察": "四级警长"},
    "本科": {"综合": "一级科员", "执法": "一级行政执法员", "专业": "专业技术员",
             "警察": "一级警员"},
    "大专": {"综合": "一级科员", "执法": "一级行政执法员", "专业": "专业技术员",
             "警察": "一级警员"},
    "高中": {"综合": "二级科员", "执法": "二级行政执法员", "专业": "专业技术员",
             "警察": "三级警员"},
}

# 各层级退休时的常见职级落点（按综合管理类职级序号，低 → 高）
RETIRE_BASE = {
    "central": (6, 8),      # 四级调研员 ～ 二级调研员
    "province": (6, 7),     # 四级调研员 ～ 三级调研员
    "city": (5, 6),         # 一级主任科员 ～ 四级调研员
    "county": (4, 5),       # 二级主任科员 ～ 一级主任科员
}
# 公安警员序列单独一套晋升节奏（一级警长及以下不设职级比例）
RETIRE_BASE_POLICE = {
    "central": (6, 8),      # 一级警长 ～ 三级高级警长
    "province": (6, 7),     # 一级警长 ～ 四级高级警长
    "city": (5, 7),         # 二级警长 ～ 四级高级警长
    "county": (4, 6),       # 三级警长 ～ 一级警长
}
LEVEL_NAME = {"central": "中央机关", "province": "省级机关",
              "city": "市级机关", "county": "县级及以下机关"}
RATIO_NOTE = {
    "central": "中央机关一级至四级调研员不超过机关综合管理类职位数量的 65%",
    "province": "省级机关一级至四级调研员不超过 45%",
    "city": "市级机关一级至四级调研员不超过 20%、一级至四级主任科员不超过 60%",
    "county": "县级机关三级、四级调研员不超过 10%、一级至四级主任科员不超过 60%",
}

RANK_RE = re.compile(
    r"(一级|二级|三级|四级)?(高级)?(主任科员|调研员|科员|行政执法员|主办|主管|督办|总监|专业技术员|警长|警员)"
)


def _link(pair):
    return {"name": pair[0], "url": pair[1]}


def _safe_url(url):
    url = (url or "").strip()
    if not url or url in ("无", "无。", "-", "—", "暂无", "未公开", "无官网"):
        return ""
    if not re.match(r"^https?://", url, re.I):
        url = "http://" + url
    return url


def _dedupe_links(items):
    out, seen = [], set()
    for it in items:
        if not it or not it.get("url") or it["url"] in seen:
            continue
        seen.add(it["url"])
        out.append(it)
    return out


def city_tier(work_city):
    """工作城市 → (档位标签, 说明)。粗分，仅作横向比较。"""
    c = work_city or ""
    if any(x in c for x in TIER1_CITIES):
        return "一类", "经济量级靠前，财力较强"
    if any(x in c for x in CAPITAL_CITIES):
        return "二类", "省会 / 计划单列市，财力中等偏上"
    if not c:
        return "未知", "工作城市未标注"
    return "三类", "一般地市 / 县域，财力相对有限"


def category_of(job):
    ec = job.get("exam_category") or ""
    pn = job.get("position_name") or ""
    if "警长" in pn or "警员" in pn:
        return "警察"
    if "行政执法" in ec:
        return "执法"
    if "专业技术" in ec:
        return "专业"
    if "综合管理" in ec:
        return "综合"
    if "行政执法员" in pn or "主办" in pn:
        return "执法"
    if "主管" in pn or "专业技术员" in pn:
        return "专业"
    return "综合"


def _rank_name(m):
    level, senior, base = m.group(1) or "", m.group(2) or "", m.group(3) or ""
    if base == "科员" and not level:
        return "一级科员"
    if base == "行政执法员" and not level:
        return "一级行政执法员"
    if base == "主办" and not level:
        return "四级主办"
    if base == "主管" and not level:
        return "四级主管"
    if base == "调研员" and not level:
        return "四级调研员"
    if base == "警长" and not level:
        return "四级警长"
    if base == "警员" and not level:
        return "一级警员"
    if base in ("督办", "总监") and not level:
        return ""
    return level + senior + base


def ceiling_rank(job, cat):
    """岗位名含「……及以下」时，返回其职级上限；否则返回 None（不把岗位名当终身上限）。"""
    pn = job.get("position_name") or ""
    if "及以下" not in pn:
        return None
    ranks = []
    for m in RANK_RE.finditer(pn):
        name = _rank_name(m)
        if name in LADDERS[cat]:
            ranks.append(name)
    if not ranks:
        return None
    return max(ranks, key=lambda x: LADDERS[cat].index(x))


def _org_tier(job):
    lvl = job.get("org_level") or ""
    if "中央" in lvl:
        return "central"
    if lvl.startswith("省"):
        return "province"
    if lvl.startswith("市"):
        return "city"
    return "county"


def _funding(job):
    ot = job.get("org_type") or ""
    lvl = job.get("org_level") or ""
    if "参照公务员法管理" in ot:
        return "中央财政保障（参公事业单位）", "参公事业编制", "central"
    if "中央" in ot or "中央" in lvl:
        if "本级" in ot or "党群" in ot or "群团" in ot:
            return "中央财政本级保障", "行政编制", "central"
        return "中央财政垂直保障", "行政编制（中央垂管）", "central"
    if lvl.startswith("省"):
        return "省级财政保障", "行政编制", "local"
    if lvl.startswith("市"):
        return "市级财政保障", "行政编制", "local"
    return "县（区）级财政保障", "行政编制", "local"


def build_index(jobs):
    """按单位代码聚合本轮招录规模，作为「编制增量」的公开代理。"""
    idx = {}
    for j in jobs or []:
        code = (j.get("dept_code") or "").strip() or (j.get("dept_name") or "").strip()
        if not code:
            continue
        rec = idx.setdefault(code, {"positions": 0, "headcount": 0,
                                    "agencies": set(), "cities": set()})
        rec["positions"] += 1
        try:
            rec["headcount"] += int(j.get("headcount") or 0)
        except (TypeError, ValueError):
            pass
        if j.get("agency"):
            rec["agencies"].add(j["agency"])
        if j.get("work_city"):
            rec["cities"].add(j["work_city"])
    for rec in idx.values():
        rec["agencies"] = len(rec["agencies"])
        rec["cities"] = len(rec["cities"])
    return idx


def _fiscal_item(job, dept_url):
    source, staff_type, scope = _funding(job)
    city = (job.get("work_city") or "").strip()
    tier, tier_note = city_tier(city)
    stability = "稳定性强" if scope == "central" else {
        "一类": "较强", "二类": "中等", "三类": "一般", "未知": "待核",
    }.get(tier, "一般")
    if scope == "central":
        value = "%s · %s（地区财力%s，%s）" % (source, city or "工作地未标注", tier, stability)
        tag = "中央财政"
    else:
        value = "%s · %s（财力%s，%s）" % (source, city or "工作地未标注", tier, stability)
        tag = "地方财政"
    basis = (
        "单位类型「%s」、机构层级「%s」→ %s。地区财力按工作城市经济量级粗分："
        "一类为北京/上海/深圳/广州/南京/苏州/杭州等，二类为省会及计划单列市，三类为其他地市/县域。"
        "具体预算数、财政拨款数请以单位公开的部门预算为准。"
    ) % (job.get("org_type") or "未标注", job.get("org_level") or "未标注", source)
    links = [_link(LINKS["mof_central"]), _link(LINKS["mof_dept"])] if scope == "central" \
        else [_link(LINKS["mof_prov"])]
    if dept_url:
        links.append({"name": "单位官网", "url": dept_url})
    return {
        "key": "fiscal", "name": "财政水平", "value": value, "tag": tag,
        "basis": basis + " 城市档位依据：%s。" % tier_note,
        "links": _dedupe_links(links),
    }


def _staffing_item(job, index, staff_type, dept_url):
    code = (job.get("dept_code") or "").strip() or (job.get("dept_name") or "").strip()
    rec = (index or {}).get(code) or {}
    n, hc = int(rec.get("positions") or 0), int(rec.get("headcount") or 0)
    ag = int(rec.get("agencies") or 0)
    value = "%s · 编制数未公开" % staff_type
    if n:
        value += "；本轮国考该单位公开招录 %d 个职位 / %d 人" % (n, hc)
        if ag > 1:
            value += "（覆盖 %d 个用人司局）" % ag
    basis = (
        "国考职位表不含行政编制数、实有人数。招录规模按同一单位代码（%s）聚合，"
        "只反映本轮编制增量需求，不等于编制总数。编制数可在单位「三定」规定或"
        "部门预算中的「部门编制及实有人数」一节核实。"
    ) % (code or "未标注")
    links = [_link(LINKS["exam"]), _link(LINKS["scopsr"])]
    if dept_url:
        links.append({"name": "单位官网", "url": dept_url})
    return {
        "key": "staffing", "name": "人员编制", "value": value, "tag": "未公开",
        "basis": basis, "links": _dedupe_links(links),
    }


def _entry_item(job, profile, cat):
    edu = (profile or {}).get("education") or ""
    if "博士" in edu:
        key = "博士"
    elif "硕士" in edu:
        key = "硕士"
    elif "本科" in edu:
        key = "本科"
    elif "大专" in edu:
        key = "大专"
    elif "高中" in edu or "中专" in edu:
        key = "高中"
    else:
        key = ""
    if not key:
        return {
            "key": "entry_rank", "name": "入职职位", "value": "学历未填，暂无法测算",
            "tag": "待补充", "basis": "请先在「我的」页填写最高学历。",
            "links": [_link(LINKS["entry"])],
        }
    name = ENTRY[key][cat]
    ladder = LADDERS[cat]
    ceiling = ceiling_rank(job, cat)
    cap_note = ""
    if ceiling and ladder.index(name) > ladder.index(ceiling):
        name = ceiling
        cap_note = "；岗位名称含「及以下」，按职级上限「%s」封顶" % ceiling
    elif ceiling:
        cap_note = "；岗位职级上限为「%s」" % ceiling
    work_years = 0
    try:
        work_years = int((profile or {}).get("work_years") or
                         (profile or {}).get("grassroots_years") or 0)
    except (TypeError, ValueError):
        work_years = 0
    value = "%s（%s基准%s）" % (name, key, cap_note)
    if cat == "警察":
        basis = (
            "公安执法勤务警员职务序列单独设置（三级警员→二级警员→一级警员→四级警长→…→一级警长）。"
            "按学历估算：硕士→四级警长、本科/大专→一级警员、博士→三级警长%s。"
            "公安岗位的任职定级以招录机关核定为准。"
        ) % (cap_note or "；岗位名称未写「及以下」，未按岗位名封顶")
        links = [_link(LINKS["police"]), _link(LINKS["entry"])]
    else:
        basis = (
            "《新录用公务员任职定级规定》（2019 修订）第四条：硕士→四级主任科员/四级主办/四级主管，"
            "本科→一级科员/一级行政执法员/专业技术员，博士→二级主任科员/二级主办/二级主管。"
            "本岗位按「%s」口径测算%s。"
        ) % (CATEGORY_NAME[cat], cap_note or "；岗位名称未写「及以下」，未按岗位名封顶")
        links = [_link(LINKS["entry"])]
    if work_years:
        basis += (
            " 另有 %d 年工作经历，按同条「具有工作经历的，可根据其资历和工作年限，"
            "比照本机关同等条件人员，确定职级与级别」，有可能高定，最终以录用机关核定为准。"
        ) % work_years
    return {
        "key": "entry_rank", "name": "入职职位", "value": value, "tag": "按学历",
        "basis": basis, "links": _dedupe_links(links),
    }


def _retire_item(job, profile, cat):
    tier = _org_tier(job)
    base = RETIRE_BASE_POLICE[tier] if cat == "警察" else RETIRE_BASE[tier]
    lo, hi = base
    ladder = LADDERS[cat]
    ceiling = ceiling_rank(job, cat)
    capped = False
    if ceiling:
        ci = ladder.index(ceiling)
        if ci <= lo:
            lo = hi = ci
            capped = True
        elif ci < hi:
            hi = ci
            capped = True
    # 入职职级高于预测下限时，下限至少从入职职级起算
    edu = (profile or {}).get("education") or ""
    ekey = "博士" if "博士" in edu else ("硕士" if "硕士" in edu else
                                        ("本科" if "本科" in edu else
                                         ("大专" if "大专" in edu else "")))
    if ekey:
        ei = ladder.index(ENTRY[ekey][cat])
        lo = max(lo, ei)
        if hi < lo:
            hi = lo
    if lo == hi:
        value = "%s（预测%s）" % (ladder[lo], " · 岗位职级上限封顶" if capped else "")
    else:
        value = "%s～%s（预测%s）" % (ladder[lo], ladder[hi],
                                    " · 已按岗位上限封顶" if capped else "")
    if cat == "警察":
        ratio = "公安执法勤务警员职务序列单独设置，一级警长及以下职级不设职级比例"
        links = [_link(LINKS["police"])]
    else:
        ratio = RATIO_NOTE[tier] + "；晋升最低任职年限为每级 2 年（年度考核优秀可缩短半年，基本称职/不定等次不计年限）"
        links = [_link(LINKS["parallel"])]
        if cat != "综合":
            links.append(_link(LINKS["category"]))
    basis = (
        "按机构层级「%s」推算：%s。按正常晋升节奏推算至退休前，不含领导职务晋升、"
        "机构改革、个人考核等变量，仅为区间预测，不是承诺。"
    ) % (LEVEL_NAME[tier], ratio)
    if capped:
        basis += (" 本岗位名称含「及以下」，预测按岗位职级上限「%s」封顶；"
                  "若后续转任更高职级岗位，可突破该上限。") % ceiling
    return {
        "key": "retire_rank", "name": "预计退休职位", "value": value, "tag": "预测",
        "basis": basis, "links": _dedupe_links(links),
    }


def build_insight(job, profile=None, index=None):
    """岗位 → 单位洞察。所有结论都可序列化为 JSON。"""
    profile = profile or {}
    cat = category_of(job)
    dept_url = _safe_url(job.get("dept_website") or "")
    source, staff_type, _scope = _funding(job)
    items = [
        _fiscal_item(job, dept_url),
        _staffing_item(job, index, staff_type, dept_url),
        _entry_item(job, profile, cat),
        _retire_item(job, profile, cat),
    ]
    entry = next((x for x in items if x["key"] == "entry_rank"), {})
    code = (job.get("dept_code") or "").strip() or (job.get("dept_name") or "").strip()
    rec = (index or {}).get(code) or {}
    hc = int(rec.get("headcount") or 0)
    brief = "%s · 入职 %s · 编制未公开" % (
        source.replace("保障", ""),
        (entry.get("value") or "").split("（")[0],
    )
    if hc:
        brief += "（本轮招 %d 人）" % hc
    return {
        "category": cat,
        "category_name": CATEGORY_NAME[cat],
        "brief": brief,
        "items": items,
    }
