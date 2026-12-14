# -*- coding: utf-8 -*-
"""岗位方向标签 —— 解决「同名不同方向」的历史分错配。

背景（2026-10-20 实测踩到的坑）：
  人行省分行的「综合业务部门一级主任科员及以下」在同一个部门下有 7~8 个，
  分别招 经济金融 / 会计 / 法律 / 金融科技 / 数学统计，职位名称完全一样。
  职位代码每年重编，用 (dept_code, job_code) 直接对上去，
  2027 的「金融科技岗」会挂到 2026 的「法律岗」上（实测：宁波 116.1 分就是这么来的）。

判定原则：
  · 先看 major（专业）——这是官方硬条件，比描述可靠。但**必须用学科名/代码**，不能用「金融科技」这个词：
    经济金融岗的专业列表里本身就写着「金融科技、金融审计、计算金融」，用词判会把经济岗误判成科技岗。
  · **专业列表里出现「计算机」≠ 这个岗是技术岗**。2026-10-22 实测：人行「集中采购中心」的专业是
    「金融、法律、会计、计算机科学与技术」，只因为含计算机就被判成 tech，128.3 分被挂到科技岗样本里。
    所以技术专业必须占**主导**（>50%，或恰好半数且描述也是技术），否则只是「这个专业也能报名」。
  · major 判不出来（写「不限」「见备注」或多方向混写）才退回 position_desc 的动作词。
  · 描述兜底也不认裸「金融科技 / 科技管理」：经济金融岗的描述模板固定写着「…金融科技管理以及央行内部综合管理…」，
    用它判会把整类经金岗判成科技岗（实测 2025 业务司局三 127 分就是这么挂错的）。
"""

import re
from collections import Counter

# 学科 → 方向。**顺序即优先级**，不能随意调换：
#   tech 用具体学科代码，不会误伤 → 最先；
#   econ 必须在 acc 之前，因为经济金融岗的专业清单里本身就混着「金融审计」「金融数学」
#   （实测：先判 acc 会把「国际金融、…、金融审计、计算金融」整条判成会计岗）。
_MAJOR_RULES = [
    ("tech", r"0810|0809|0812|0835|0839|0854|信息与通信|通信工程|电子科学与技术|电子信息|"
             r"计算机|软件工程|网络空间|人工智能|大数据|数据科学|控制科学与工程|仪器科学"),
    ("econ", r"经济金融类|^金融$|^金融类$|国际金融|世界经济|西方经济学|货币银行|计量经济|数量经济|"
             r"金融工程|金融数学|金融审计|计算金融|经济学|财政学|税务|国际贸易|保险"),
    ("acc",  r"会计|财务管理|审计"),
    ("law",  r"法学|法律|0301|0351|宪法|刑法|民商法"),
    ("stat", r"统计学|数学|应用数学|0714|0701"),
]

# 描述动作词 → 方向（major 不够用时兜底）
# ⚠️ tech 里不要放「金融科技」「科技管理」：这两个词在经金岗的描述模板里到处都是
# ⚠️ 也不放「通信行业」：通信管理局的「政策法规处 / 办公室」描述是
#    「党建、信访、通信行业管理政策法规解读」，用它判会把文秘岗算成技术岗。用「信息通信」足够。
# ⚠️ 也不放裸「技术研究」：公安部「法医 / 毒理 / 枪弹检验」的描述都是「…检验鉴定和技术研究」，
#    实测会把法医岗算成科技岗（2026-10-22 全库体检抓到 8 条）。要写就写「信息技术」。
_DESC_RULES = [
    ("tech", r"信息技术|信息科技|科技建设|科技监管|科技风险|技术监管|"
             r"系统开发|系统运维|系统运行维护|信息系统|平台开发|系统集成|"
             r"信息化|电子政务|电子设备|软硬件|网络安全|网络.{0,2}信息安全|"
             r"信息通信|移动通信|通信设备|软件|数据(?:分析|挖掘|研判|治理|管理)|人工智能|"
             r"计算机"),
    ("acc",  r"会计|财务|审计"),
    ("law",  r"法律|法规|法务|诉讼|复议|立法|规章"),
    ("stat", r"统计(?:调查|分析|核算)|经济金融信息统计|数据统计"),
    ("econ", r"货币信贷|金融稳定|金融服务|外汇管理|宏观审慎|金融研究|金融市场|金融风险|货币政策"),
]

_ORDER = ("econ", "acc", "law", "stat")

_LABEL = {"tech": "科技/信息", "econ": "经济金融", "acc": "会计财务",
          "law": "法律", "stat": "统计", "other": "综合/其他"}

_SEP = re.compile(r"[、，,;；/]+")


def _major_hits(major):
    """专业串 → (各方向命中的专业项数, 总项数)。

    「计算机科学与技术、电子科学与技术」→ tech 2/2；
    「金融、法律、会计、计算机科学与技术」→ tech 1/4（只是可报，不是技术岗）。
    """
    cnt = Counter()
    toks = [t.strip() for t in _SEP.split(major or "") if len(t.strip()) >= 2]
    for t in toks:
        for code, pat in _MAJOR_RULES:
            if re.search(pat, t):
                cnt[code] += 1
                break
    return cnt, len(toks)


def _desc_dir(desc):
    """描述命中的第一个方向（同 _DESC_RULES 顺序）。"""
    for code, pat in _DESC_RULES:
        if re.search(pat, desc or ""):
            return code
    return None


def classify(job):
    """返回 (code, label)。code ∈ tech/econ/acc/law/stat/other。"""
    major = (job.get("major") or "").replace(" ", "")
    desc = (job.get("position_desc") or "").replace(" ", "")

    cnt, total = _major_hits(major)
    if cnt:
        tech = cnt["tech"]
        ddir = _desc_dir(desc)
        # 「或本科为电子、计算机」这种写法 = 大杂烩岗：专业给了两套互斥路径，
        # 描述又不说技术（西藏综合处室：党建、综合文稿起草）→ 不能算技术岗。
        mixed_or = ("或" in major) and ddir != "tech"
        if tech:
            dirs = len([c for c in cnt if cnt[c]])
            # 技术专业必须占主导（>50%；恰好半数时看描述是不是也在做技术）。
            # 但**专业混着好几个方向**时要看描述：通信管理局「政策法规处」的专业写着
            # 「法学、政治学、…、电子科学与技术、信息与通信工程」，「办公室」写着
            # 「或本科为电子、计算机」，这类文秘岗的计算机项只是「也能报」，不是技术岗。
            ok = tech * 2 > total or (tech * 2 == total and ddir == "tech")
            if ok and (mixed_or or (dirs >= 2 and ddir != "tech")):
                ok = False
            if ok:
                return "tech", _LABEL["tech"]
        # ⚠️ 顺序很重要：**科技要排在统计前面**。
        # 税务局/海关/气象这类大岗的专业常写成「数学类、统计学类、电子信息类、计算机类」，
        # 遍历到 stat 就返回 → 一个 0810/0812 能报的技术岗被标成「统计」，
        # 于是历史分去跟「统计学、数学」的岗位比（实测 373 个可报岗里 180 个被误标成统计）。
        # 描述里没有任何方向信息时，专业能对上技术就按技术走。
        for code in ("econ", "acc", "law"):
            if cnt[code]:
                return code, _LABEL[code]
        # 描述明确在做统计（抽样调查/统计分析）时不能抢成技术岗
        if tech and not mixed_or and ddir != "stat":
            return "tech", _LABEL["tech"]
        if cnt["stat"]:
            return "stat", _LABEL["stat"]

    d = _desc_dir(desc)
    if d:
        return d, _LABEL[d]
    return "other", _LABEL["other"]


def describe(job, maxlen=52):
    """岗位描述首句，给前端/报告用。"""
    d = (job.get("position_desc") or "").strip()
    if not d:
        return ""
    d = re.split(r"[。；;]", d)[0]
    return d if len(d) <= maxlen else d[:maxlen] + "…"


def profile_direction(profile):
    """画像的专业方向（信息与通信工程 → tech）。"""
    mj = "、".join(profile.get("major_names") or []) or (profile.get("major") or "")
    return classify({"major": mj, "position_desc": ""})


def desc_confirms(job, code):
    """岗位描述本身是不是做这个方向的事（专业限定 vs 实际工作内容）。

    区分两类岗：
      · 人行「从事金融科技建设和管理」→ major 限 0810 且描述也是技术 → 强对口
      · 税务「从事税务稽查工作」但 major 限「电子信息类、计算机类」
        → 专业能报，工作内容其实是稽查，只是需要会数据分析 → 专业可报·工作偏业务
    这个区别对「值不值得去」影响很大，不能混为一谈。
    """
    desc = (job.get("position_desc") or "").replace(" ", "")
    for c, pat in _DESC_RULES:
        if c == code and re.search(pat, desc):
            return True
    return False


FIT_LABEL = {3: "强对口", 2: "专业可报·工作偏业务", 1: "跨方向", 0: "不对口"}
FIT_SCORE = {3: 100.0, 2: 62.0, 1: 30.0, 0: 0.0}


def fit_of(job, profile_dir):
    """返回 (fit 0~3, label)。"""
    jd = classify(job)[0]
    if jd == profile_dir:
        return (3, FIT_LABEL[3]) if desc_confirms(job, jd) else (2, FIT_LABEL[2])
    if jd == "other":
        return 2, "专业不限·方向不明"
    return 1, FIT_LABEL[1]
