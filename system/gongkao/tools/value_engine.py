# -*- coding: utf-8 -*-
"""
性价比 / 上岸概率引擎（v1）

解决的问题：`match_positions.py` 只能拿「招录人数 + 进面比例」当机会代理，因为**当年职位表没有分数线**。
这里把近 3 年真实进面分接进来，再叠上城市房价与待遇，算出两件用户真正关心的事：

  ① 这个岗大概要考多少分（cutoff_pred）—— 有历史同岗实测就点对点，没有就降级到同口径，再没有就到部门级
  ② 考上之后，工资买得起这个城市的房吗（房价收入比 price_income_ratio）

历史关联必须**先判方向、再看位置**（2026-10-20 修正）：
  职位代码每年重编，同名岗位可能完全换了方向。人行省分行的「综合业务部门一级主任科员及以下」
  一个部门下有 5 种方向（经济金融/会计/法律/金融科技/统计），只按代码对，
  2027 的金融科技岗会挂到 2026 的法律岗上（实测：宁波 116.1 分就是法学岗的分）。

  L1 同 (部门 + 职位代码 + 同方向)                       → 点对点，年度加权 3:2:1
  L2 同 (部门 + 司局 + 学历 + 政治面貌 + 基层年限 + 方向)  → 同口径中位数
  L3 同机构名同城 → 同类型同城 → 同省同层级 → 同省（逐级放宽，均要求同方向）
  L4 同类型全国 + 同方向                                  → 跨省参照，仅作量级参考
  兜底  无同方向历史 → 显示「—」，不编。

方向（direction.py）按专业字段判定，专业写得含糊才看职位描述；
另给一维「工作对口」，区分「人行金融科技岗」和「税务局稽查岗（也招计算机类）」。

综合分权重：难度 35 + 性价比 35 + 对口 15 + 城市 15。

⚠️ 诚实性约定：
  - 房价 / 待遇全部来自 `data_ref/cost_model.json`，每条带 source / as_of / confidence，界面上可改。
  - 收入是**估算区间**，不是官方数据；国考垂管系统与同城省考存在差异，已用 central_factor 折算并标注。
  - 没有历史分的岗位不编分数，`cutoff_src` 里写明「无历史参照」。

用法：
    python tools/value_engine.py [画像json] [topN]
"""
import json
import os
import re
import sys
from collections import Counter, defaultdict

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
IMPORT_DIR = os.path.join(ROOT, "data", "gongkao", "import")
REF_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data_ref")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import match_positions as M                                              # noqa: E402
import export_profile as E                                               # noqa: E402
import direction as DIR                                                  # noqa: E402

HISTORY_PATH = os.path.join(IMPORT_DIR, "history_scores.jsonl")
COST_PATH = os.path.join(REF_DIR, "cost_model.json")

# 年度权重：越近越可信
YEAR_WEIGHT = {"2026国考": 3.0, "2025国考": 2.0, "2024国考": 1.0}

# 分数口径：这两类岗考三门（行测+申论+专业科目）按比例合成，满分 100，
# 实测分布 50~75 分；普通岗是行测+申论，实测 95~150 分。**不是同一把尺子，混算会得出荒谬结论**
# （实测把 56.1 分的证监岗排到第 1 名）。必须分组。
SCHEME_MIXED_KEYS = ("证监", "金融监管", "公安机关人民警察", "非通用语")

_hist_cache = None
_hist_index = None
_cost_cache = None


def score_scheme(position_attr):
    """→ "mixed"（含专业科目，百分制合成）或 "normal"（行测+申论）。"""
    a = position_attr or ""
    return "mixed" if any(k in a for k in SCHEME_MIXED_KEYS) else "normal"


SCHEME_LABEL = {"normal": "行测+申论", "mixed": "行测+申论+专业科目（合成分）"}


# ── 数据加载 ────────────────────────────────────────────────────────────

_hist_lock = __import__("threading").Lock()


def load_history(force=False):
    """读历史库。**剔除 0 分**（证监会等岗位有大量 score_first=0.0 的未公布记录，
    当 0 分会把预测分整体拉垮）。

    58MB / 5.9 万行，解析约 0.6s。加锁是因为 ThreadingHTTPServer 是多线程的，
    前端首屏会并发打几个接口，不锁就会重复解析同一份大文件（实测把首屏拖到 80s+）。
    """
    global _hist_cache, _hist_index
    if _hist_cache is not None and not force:
        return _hist_cache
    with _hist_lock:
        if _hist_cache is not None and not force:      # 双检：等锁期间别人可能已经加载完
            return _hist_cache
        rows = []
        if os.path.isfile(HISTORY_PATH):
            with open(HISTORY_PATH, encoding="utf-8") as f:
                raw = [json.loads(l) for l in f if l.strip()]
            rows = [h for h in raw if (h.get("score_first") or 0) > 0]
        idx = defaultdict(list)
        for h in rows:
            idx[(h.get("dept_code", ""), h.get("job_code", ""))].append(h)
        _hist_cache, _hist_index = rows, idx
    return _hist_cache


def history_index():
    if _hist_index is None:
        load_history()
    return _hist_index


def warmup():
    """预热：把 27MB 岗位表 + 58MB 历史库 + 索引全部装进内存。

    实测不预热时首个 /api/value 请求要 80s+（冷磁盘 + 前端并发多个接口各解析一遍大文件），
    预热后 1~2s。服务启动时就该做，别让用户等。
    """
    import time
    t0 = time.time()
    M.load_jobs()
    t1 = time.time()
    hist = load_history()
    t2 = time.time()
    build_indexes(hist)
    t3 = time.time()
    cost_model()
    return {"jobs_s": round(t1 - t0, 2), "history_s": round(t2 - t1, 2),
            "index_s": round(t3 - t2, 2), "total_s": round(time.time() - t0, 2),
            "jobs": len(M._JOBS_CACHE or []), "history": len(hist)}


def cost_model():
    global _cost_cache
    if _cost_cache is None:
        with open(COST_PATH, encoding="utf-8") as f:
            _cost_cache = json.load(f)
    return _cost_cache


# ── 城市 / 收入 ─────────────────────────────────────────────────────────

def resolve_city(work_city):
    """工作地点串 → (省, 市, 是否县域, 命中方式)。

    国考工作地点写法极不规范：「北京市」「江苏省苏州市昆山市」「浙江省杭州市萧山区」
    「内蒙古自治区锡林郭勒盟锡林浩特市」。按 区县映射 → 市名最长包含 两轮解析。
    """
    cm = cost_model()
    t = (work_city or "").strip()
    if not t:
        return "", "", False, "空"
    prov = ""
    for p in ("北京", "江苏", "浙江"):
        if p in t:
            prov = p
            break

    # ① 区县映射：先找最长的区县名
    districts = cm.get("districts", {})
    hit_d, hit_len = "", 0
    for d in districts:
        if d.startswith("_"):
            continue
        if d in t and len(d) > hit_len:
            hit_d, hit_len = d, len(d)
    if hit_d:
        return districts[hit_d], districts[hit_d], True, "区县映射(%s)" % hit_d

    # ② 市名包含：取最长匹配，避免「苏州」被「宿州」类近名干扰
    best, blen = "", 0
    for name in cm["cities"]:
        if name in t and len(name) > blen:
            best, blen = name, len(name)
    if best:
        # 「江苏省宿迁市泗阳县」没进 districts 表，靠后缀判县域
        county = any(x in t for x in ("县", "县级市")) and best not in ("北京",)
        return cm["cities"][best]["province"], best, county, "市名匹配"
    return prov, "", False, "未收录"


def central_factor(dept_name):
    """中央垂管系统相对同城公务员平均的折算系数。"""
    cf = cost_model()["_meta"]["central_factor"]
    for k, v in cf.items():
        if k.startswith("_"):
            continue
        if k in (dept_name or ""):
            return v, k
    return cf["default"], "默认"


def city_cost(work_city, dept_name):
    """→ dict：房价、全包收入、扣除生活成本后的净收入、净房价收入比、全部依据。"""
    cm = cost_model()
    meta = cm["_meta"]
    living = meta.get("living") or {}
    prov, city, county, how = resolve_city(work_city)
    rec = cm["cities"].get(city)
    fallback_used = False
    if rec:
        price = rec["price"]
        inc = dict(rec["income"])
        basis = rec["basis"]
        conf = "估算（多来源交叉核对 + 生活成本扣除）"
    else:
        fb = cm["fallback"]
        price = fb["price"]
        inc = dict(fb["income"])
        basis = fb["price_basis"] + " / " + fb["income_basis"]
        conf = "未收录城市 · 用全国百城中位兜底 + 生活成本扣除"
        fallback_used = True

    ck, ck_name = central_factor(dept_name)
    cty = meta["county_factor"]["value"] if county else 1.0
    adj = ck * cty

    out_inc = {k: round(v * adj, 1) for k, v in inc.items()}
    sqm = meta["house_sqm"]
    house_total = price * sqm / 10000.0                     # 万元
    gross_mid = out_inc["mid"]
    ratio_gross = round(house_total / gross_mid, 2) if gross_mid else None

    # ── 生活成本：城市租金 + 全国城镇居民人均餐饮 / 交通 / 其他必需 ──
    codes = meta.get("city_url_codes") or {}
    code = codes.get(city, "")
    price_url = ("https://m.creprice.cn/city/%s.html" % code) if code \
        else meta.get("price_source_url", "")
    rent_url = ("https://m.creprice.cn/city/%s.html?type=lease" % code) if code \
        else living.get("rent_source_url", "")
    rents = living.get("rents") or {}
    rent_psm = rents.get(city) or living.get("fallback_rent", 20)
    area = living.get("rent_area_sqm", 30)
    rent_month = round(rent_psm * area, 0)
    rent_year = round(rent_month * 12, 0)
    food = living.get("food_year", 10155)
    transport = living.get("transport_year", 5251)
    other = living.get("other_year", 0)
    living_year = rent_year + food + transport + other
    cash_ratio = living.get("cash_ratio", 1.0)
    cash_income = round(gross_mid * cash_ratio, 2)           # 万元
    net_income = round(cash_income - living_year / 10000.0, 2)   # 万元
    has_net = net_income > 0
    ratio = round(house_total / net_income, 2) if has_net else None
    # 净结余每年能买多少平
    sqm_per_year = round(net_income * 10000.0 / price, 1) if has_net and price else 0.0

    out_living = {
        "rent_psm": rent_psm,
        "rent_area_sqm": area,
        "rent_month": rent_month,
        "rent_year": rent_year,
        "food_year": food,
        "transport_year": transport,
        "other_year": other,
        "total_year": living_year,
        "rent_year_wan": round(rent_year / 10000.0, 2),
        "food_wan": round(food / 10000.0, 2),
        "transport_wan": round(transport / 10000.0, 2),
        "other_wan": round(other / 10000.0, 2),
        "total_wan": round(living_year / 10000.0, 2),
    }
    sources = {
        "price": {"name": meta.get("price_source_name", ""), "url": price_url,
                  "as_of": meta.get("price_as_of", "")},
        "price_check": {"name": meta.get("price_crosscheck_name", ""),
                        "url": meta.get("price_crosscheck_url", ""),
                        "as_of": meta.get("price_as_of", "")},
        "income": {"name": meta.get("income_source_name", ""),
                   "url": meta.get("income_source_url", ""),
                   "as_of": meta.get("income_as_of", "")},
        "living": {"name": living.get("source_name", ""),
                   "url": living.get("source_url", ""), "as_of": "2025"},
        "rent": {"name": living.get("rent_source_name", ""),
                 "url": rent_url, "as_of": "2026-09"},
    }

    return {
        "province": prov, "city": city, "county": county, "resolve": how,
        "price": price, "price_note": "%s 元/㎡（%s，%s）" % (
            price, meta["price_scheme"], meta.get("price_as_of", "")),
        "income": out_inc,
        "income_raw": inc,
        "income_cash": cash_income,
        "cash_ratio": cash_ratio,
        "central_factor": ck, "central_sys": ck_name,
        "county_factor": cty, "adjust": round(adj, 3),
        "house_total_wan": round(house_total, 1), "house_sqm": sqm,
        "living": out_living,
        "net_income": net_income,
        "price_income_ratio": ratio,
        "price_income_ratio_gross": ratio_gross,
        "sqm_per_year": sqm_per_year,
        "basis": basis,
        "confidence": conf,
        "fallback": fallback_used,
        "sources": sources,
    }


# ── 历史分数线关联 ──────────────────────────────────────────────────────

def _median(xs):
    xs = sorted(x for x in xs if x)
    if not xs:
        return None
    n = len(xs)
    return xs[n // 2] if n % 2 else round((xs[n // 2 - 1] + xs[n // 2]) / 2.0, 1)


PROV_PREFIX = ("国家税务总局", "中国人民银行", "北京", "天津", "上海", "重庆", "内蒙古", "黑龙江",
               "河北", "山西", "辽宁", "吉林", "江苏", "浙江", "安徽", "福建", "江西",
               "山东", "河南", "湖北", "湖南", "广东", "广西", "海南", "四川", "贵州",
               "云南", "西藏", "陕西", "甘肃", "青海", "宁夏", "新疆")
RE_LEFTOVER = re.compile(r"^(省|市|区|自治区|维吾尔|回族|壮族|省分行|市分行|分行|支行|分局)")


def dept_kind(name):
    """部门名 → 部门类型，剥掉省/市前缀。

    江苏省通信管理局 → 通信管理局
    国家税务总局江苏省税务局 → 税务局（剥两轮：「国家税务总局」→「江苏省」→ 残留「省」）
    这样「本省近年没招」的岗位还能落到全国同类型的锚点上。
    """
    t = (name or "").strip()
    changed = True
    while changed:
        changed = False
        for p in PROV_PREFIX:
            if t.startswith(p) and len(t) > len(p):
                t = t[len(p):]
                changed = True
    t = RE_LEFTOVER.sub("", t).strip()
    return t or (name or "")


def hist_scheme(h):
    """历史记录的口径。2025 部分 sheet 没有「职位属性」列，用部门名兜底。"""
    if h.get("position_attr"):
        return score_scheme(h["position_attr"])
    dn = h.get("dept_name", "")
    if "证券监督管理" in dn or "金融监督管理" in dn:
        return "mixed"
    return "normal"


MAX_POINTS_PER_YEAR = 60      # 图上一年最多画多少个点（再多会糊成一片）
MAX_POINTS_TOTAL = 240        # 明细一次最多给多少条（够追溯，又不至于把接口撑爆）
PAGE_SAMPLES = 8              # 列表态只给前几条，够 verify_hist 用；完整明细走 /api/job/detail


# ── 「我能不能报」：跟方向无关的硬资格 ────────────────────────────────────
# 方向（direction.py）回答的是「这条分跟我的竞争池像不像」；
# 这里回答的是「这条记录的专业条件我到底能不能报」——后者是硬的，不能靠推测。
_USER = {"majors": [], "classes": {}, "profile": None, "loaded": False}
_MINE_CACHE = {}


def set_user_major(majors=None, classes=None, profile=None):
    """把用户专业挂到引擎上（server 调用 / run() 内部自动调）。

    不设也能跑，只是 `mine` 全为 False；所以千万别在别处硬编码专业名。
    """
    _USER["majors"] = [m for m in (majors or []) if m]
    _USER["classes"] = classes or {}
    _USER["profile"] = profile or ({"major_names": _USER["majors"]} if _USER["majors"] else None)
    _USER["loaded"] = bool(_USER["majors"])
    _MINE_CACHE.clear()                                      # 换画像就得重算


def _ensure_user(profile=None):
    if _USER["loaded"] or not profile:
        return
    try:
        p = M.normalize_profile(profile)
        set_user_major(p.get("major_names") or [], M.resolve_classes(p), p)
    except Exception:                                        # 画像异常不该炸主流程
        _USER["loaded"] = True


def _major_hit_in(text):
    """历史记录的专业串里，有没有命中用户专业。

    ⚠️ 必须直接调 `M.major_allowed`，**不能自己抄一份子串判断**：
    列表页说「可报」、点开历史分却说「专业不符」，这种前后矛盾比判错更伤信任
    （2026-10-22 老大一句「那不准啊」就是被这类不一致逼出来的）。
    """
    t = (text or "").strip()
    if not t:
        return False, ""
    if not _USER["loaded"] or not _USER["profile"]:
        return False, ""
    try:
        ok, lvl, why = M.major_allowed(_USER["profile"], t, _USER["classes"])
    except Exception:
        return False, ""
    if not ok:
        return False, ""
    return True, why


def _is_mine(h):
    # 缓存：run() 会对 373 个岗位 × 上千条 L4 池反复问同一条记录，
    # 不缓存的话 major_allowed 会被调上百万次（实测会把整轮从 0.4s 拖到十几秒）。
    # 历史记录对象由 history_index 缓存持有，进程内 id 稳定。
    k = id(h)
    v = _MINE_CACHE.get(k)
    if v is None:
        v = _major_hit_in(h.get("major"))[0]
        _MINE_CACHE[k] = v
    return v


def _mine_why(h):
    ok, why = _major_hit_in(h.get("major"))
    return why if ok else ""


def _mine_first(pool):
    """同方向样本池 → **优先只用「你的专业可报」的那些**。

    为什么：方向只是分数可比性的代理，报名资格才是硬的。人行「业务司局」那条
    （专业栏写 0810/0812/0809）和「反洗钱中心」那条（只招 0812 计算机）同属科技方向，
    但后者用户根本报不了，把它算进中位数等于拿别人的竞争池给自己估分。

    保守起见：可报记录不足 2 条就不筛（宁可样本多、并在 note 里承认混了），
    否则会把只有 1 条可报岗的岗位直接打回「无历史参照」。
    """
    if not _USER["loaded"]:
        return pool, ""
    mine = [h for h in pool if _is_mine(h)]
    if len(mine) >= 2 and len(mine) < len(pool):
        return mine, "；已剔除 %d 条专业栏不含你专业的记录" % (len(pool) - len(mine))
    return pool, ""


def _sample(h):
    """一条历史分数记录 → 可追溯的明细。

    前端悬浮/表格要把「这个分到底出自哪份文件、哪个部门的哪个职位」写清楚，
    所以这里带上 source_file + sheet —— 这是能落到具体表格的唯一凭据。

    ⚠️ 还必须带 **major / desc / dir**：职位名全一样（人行一堆「综合业务部门一级主任科员及以下」），
    只给部门 + 职位名，用户根本没法判断这条到底是不是同一方向的岗。
    2026-10-22 老大的原话：「这种你验证是什么岗位了吗，专业和工作描述那」。

    ⚠️ 再加一个 `mine`：这条记录的专业列表**是否含用户自己的专业**。
    老大第二句原话：「那不准啊，我是信息与通信工程，必须能报」——
    方向只是「分数可比性」的代理，报名资格才是硬的：专业列表里写着 0810，这条就必须算「我能报」，
    不能因为它的方向被判成经济金融就整条丢掉。
    """
    return {
        "exam": h.get("exam_id", ""),
        "score": h.get("score_first"),
        "dept": h.get("dept_name", ""),
        "agency": h.get("agency", ""),
        "name": h.get("position_name", ""),
        "city": h.get("work_city", ""),
        "lvl": h.get("org_level", ""),
        "dc": h.get("dept_code", ""),
        "jc": h.get("job_code", ""),
        "attr": h.get("position_attr", "") or "普通职位",
        "dir": h.get("_dir", ""),
        "dir_label": h.get("_dir_label", ""),
        "major": (h.get("major") or "").strip()[:200],
        "desc": DIR.describe(h, 86),
        "desc_full": (h.get("position_desc") or "").strip()[:320],
        "mine": _is_mine(h),
        "mine_why": _mine_why(h),
        "sheet": h.get("sheet", ""),
        "file": h.get("source_file", ""),
    }


def _series(rows, with_points=False):
    """按年度聚合折线图数据：每年一个中位点 + 上下界 +（可选）逐条明细点。"""
    by = defaultdict(list)
    for h in rows:
        if h.get("score_first"):
            by[h.get("exam_id") or "未知年度"].append(h)
    out = []
    for exam in sorted(by):
        hs = sorted(by[exam], key=lambda x: x["score_first"])
        scores = [h["score_first"] for h in hs]
        item = {"exam": exam, "n": len(scores), "median": _median(scores),
                "min": scores[0], "max": scores[-1]}
        if with_points:
            out_list = hs
            # 总量超限时**均匀抽样**（保留分布形状），并告诉前端还有多少条没画
            if len(out_list) > MAX_POINTS_PER_YEAR:
                step = len(out_list) / float(MAX_POINTS_PER_YEAR)
                out_list = [out_list[min(len(out_list) - 1, int(i * step))]
                            for i in range(MAX_POINTS_PER_YEAR)]
            item["points"] = [_sample(h) for h in out_list]
            item["shown"] = len(item["points"])
        out.append(item)
    return out


def _pack(level, pred, samples, scheme, ddir, dlabel, note, src, rows=None, with_points=False):
    rows = rows or []
    pts = _series(rows, with_points)
    # scores 保留老字段（tools/verify_hist.py 在用），列表态只给前几条
    flat = [s for year in pts for s in (year.get("points") or [])]
    if not with_points:
        flat = [_sample(h) for h in sorted(rows, key=lambda x: x.get("exam_id") or "")[:PAGE_SAMPLES]]
    mine_n = sum(1 for h in rows if _is_mine(h))
    # 一条都不可报时必须说出来：同一职位代码在不同年份可能收窄过专业范围
    # （北京东城区税务局 2025 只要「数学类、统计学类、计算机类」，2027 才放开到「电子信息类」），
    # 这种分数只能当量级，不能当「你的竞争池」。
    if _USER["loaded"] and rows and mine_n == 0:
        note = (note + "；" if note else "") + "所选记录的专业栏都不含你的专业，只能作量级参考"
    return {"level": level, "pred": pred, "samples": samples, "scores": flat,
            "series": pts, "sample_total": len(rows),
            "mine_n": mine_n,
            "scheme": scheme, "dir": ddir, "dir_label": dlabel, "note": note, "src": src}


def link_history(job, hist_idx, idx, with_points=False, profile=None):
    """返回 {level, series, pred, src, samples, scheme, dir, dir_label, note}。

    with_points=False（列表态）只给年度聚合（每年 n/中位/上下界），点明细按需再取
    —— 373 个岗位每个都带几百个点的话，接口会长到几 M，前端也画不动。

    profile：拿来判「这条历史记录的专业条件我能不能报」。传了才准；不传就只按方向走。

    pred：L1 走年度加权；L2~L4 走中位数；都无 → None（不编）。
    每一层都必须在**同分数口径 + 同岗位方向**内取样：
      · 口径：普通岗 95~150 分 vs 含专业科目岗百分制 50~75，混算无意义；
      · 方向：同名岗位在不同年份会换方向（代码重编），只按代码对会挂错人；
      · 位置：越靠近「同城同层级」越可信，宁可少样本也要近。
    """
    _ensure_user(profile)
    d, jc = job.get("dept_code", ""), job.get("job_code", "")
    scheme = score_scheme(job.get("position_attr", ""))
    ddir, dlabel = DIR.classify(job)
    note = ""

    # L1 点对点（同一职位代码 + 同方向；**或者专业条件我能报**）
    # 原来只认「同方向」：专业栏明写 0810 信息与通信工程的记录，
    # 只要被方向分类器判成经济金融/法律就整条弃用 —— 老大一句「我是信息与通信工程，必须能报」戳的就是这个。
    # 报名资格是硬的，方向只是分数可比性的代理，两者冲突时以资格为准、并在 note 里说清楚。
    hs_all = [h for h in hist_idx.get((d, jc), []) if hist_scheme(h) == scheme]
    hs = [h for h in hs_all if h.get("_dir", "other") == ddir or _is_mine(h)]
    if hs:
        num = den = 0.0
        for h in sorted(hs, key=lambda x: x["exam_id"]):
            w = YEAR_WEIGHT.get(h["exam_id"], 1.0)
            num += h["score_first"] * w
            den += w
        n_other = len(hs_all) - len(hs)
        n_mine_odd = sum(1 for h in hs if h.get("_dir", "other") != ddir)
        bits = []
        if n_other:
            bits.append("另有 %d 条既不属本方向、专业也不符，已排除" % n_other)
        if n_mine_odd:
            bits.append("其中 %d 条方向不同（%s）但专业栏含你的专业，按「可报」保留" % (
                n_mine_odd, "、".join(sorted({h.get("_dir_label") or "?" for h in hs
                                             if h.get("_dir", "other") != ddir}))))
        note = "；".join(bits)
        return _pack("L1", round(num / den, 1), len(hs), scheme, ddir, dlabel, note,
                     "点对点：同部门代码+职位代码、且（同方向 %s 或专业可报）的近 3 年实测进面分（年度加权 3:2:1）" % dlabel,
                     rows=hs, with_points=with_points)
    if hs_all:
        kinds = sorted({h.get("_dir_label") or DIR.classify(h)[1] for h in hs_all})
        note = "职位代码命中 %d 条，方向是「%s」，且专业栏都不含你的专业 —— 不能报，已弃用，改按同方向参照" % (
            len(hs_all), "、".join(kinds))

    # L2 同口径 + 同方向
    k2 = (scheme, ddir, d, job.get("agency", ""), job.get("education", ""),
          job.get("political", ""), job.get("grassroots_years", ""))
    hs2, add2 = _mine_first(idx["l2"].get(k2, []))
    if hs2:
        return _pack("L2", _median([h["score_first"] for h in hs2]), len(hs2), scheme,
                     ddir, dlabel, note + add2,
                     "同口径：同部门 + 同用人司局 + 同%s学历/%s/%s基层 + 同方向（%s）的历史中位数（%d 条）" % (
                         job.get("education", ""), job.get("political", ""),
                         job.get("grassroots_years", ""), dlabel, len(hs2)),
                     rows=hs2, with_points=with_points)

    # L3x 同机构名 + 同城 + 同方向（最贴近的部门级样本，机构级精确）
    hs3x, add = _mine_first(idx["l3exact"].get((scheme, ddir, job.get("dept_name", ""), job.get("work_city", "")), []))
    if hs3x:
        return _pack("L3", _median([h["score_first"] for h in hs3x]), len(hs3x), scheme,
                     ddir, dlabel, note + add,
                     "部门级：同一机构（%s）同城同方向（%s）的历史中位数（%d 条）" % (
                         job.get("dept_name", ""), dlabel, len(hs3x)),
                     rows=hs3x, with_points=with_points)

    # L3a 同部门类型 + 同城 + 同方向
    kind = dept_kind(job.get("dept_name", ""))
    hs3a, add = _mine_first(idx["l3city"].get((scheme, ddir, kind, job.get("work_city", "")), []))
    if hs3a:
        return _pack("L3", _median([h["score_first"] for h in hs3a]), len(hs3a), scheme,
                     ddir, dlabel, note + add,
                     "部门级：同部门同城（%s）且同方向（%s）的历史中位数（%d 条）" % (
                         job.get("work_city", ""), dlabel, len(hs3a)),
                     rows=hs3a, with_points=with_points)

    # L3b 同部门 + 同省 + 同层级 + 同方向
    prov = job.get("work_city", "")[:2]
    hs3b, add = _mine_first(idx["l3lvl"].get((scheme, ddir, kind, prov, job.get("org_level", "")), []))
    if hs3b:
        return _pack("L3", _median([h["score_first"] for h in hs3b]), len(hs3b), scheme,
                     ddir, dlabel, note + add,
                     "部门级：同部门同省同层级（%s）且同方向（%s）的历史中位数（%d 条）" % (
                         job.get("org_level", ""), dlabel, len(hs3b)),
                     rows=hs3b, with_points=with_points)

    # L3c 同部门 + 同省 + 同方向（不限层级）
    hs3c, add = _mine_first(idx["l3prov"].get((scheme, ddir, kind, prov), []))
    if hs3c:
        return _pack("L3", _median([h["score_first"] for h in hs3c]), len(hs3c), scheme,
                     ddir, dlabel, note + add,
                     "部门级：同部门同省且同方向（%s）的历史中位数（%d 条，含不同层级）" % (
                         dlabel, len(hs3c)),
                     rows=hs3c, with_points=with_points)

    # L4 同部门全国 + 同方向 —— 专治「专业完全对口但本省近年没招」的岗位
    # （江苏省通信管理局 2027 招 1 人、限定 0810，本省无历史；人行金融科技岗同理）
    hs4, add = _mine_first(idx["l4"].get((scheme, ddir, kind), []))
    if hs4:
        cities = sorted({h.get("work_city", "")[:8] for h in hs4 if h.get("work_city")})
        return _pack("L4", _median([h["score_first"] for h in hs4]), len(hs4), scheme,
                     ddir, dlabel, note + add,
                     "跨省参照：全国同部门 + 同方向（%s）历史中位数（%d 条，含 %s），省份间会有差异，仅作量级参考" % (
                         dlabel, len(hs4), "、".join(cities[:4])),
                     rows=hs4, with_points=with_points)

    return _pack("none", None, 0, scheme, ddir, dlabel, note,
                 "无历史参照（该部门近 3 年全国范围都没有同方向的可比数据）")


_idx_cache = None


def build_indexes(hist):
    """建历史索引 —— 每一层都带「方向」维度，并按「同城 → 同省同层级 → 同省 → 全国」分四级。

    ⚠️ 为什么所有索引都要带方向：
      人行省分行的「综合业务部门一级主任科员及以下」同名 7~8 个（经济金融/会计/法律/金融科技/统计），
      职位代码逐年重编，只按代码取分会把「法律岗」的分挂到「金融科技岗」上。
      实测 2026-10-20：Top1 的 116.1 分来自 2026 年的法学岗，属完全错配。

    ⚠️ 为什么要按城市分：
      税务系统的技术类岗位全国有 8000+ 条历史记录，若落到底层中位数只有 123 分，
      而江苏（尤其苏南）实际 130+。同城样本永远比全国中位数可信。
    """
    global _idx_cache
    if _idx_cache is not None:
        return _idx_cache
    idx = {"l2": defaultdict(list), "l3exact": defaultdict(list), "l3city": defaultdict(list),
           "l3lvl": defaultdict(list), "l3prov": defaultdict(list), "l4": defaultdict(list)}
    for h in hist:
        sc = hist_scheme(h)
        h["_dir"], h["_dir_label"] = DIR.classify(h)   # 打一次标签，后续按 dir 过滤 / 界面显示
        kind = dept_kind(h.get("dept_name", ""))
        prov = (h.get("work_city") or "")[:2]
        idx["l2"][(sc, h["_dir"], h.get("dept_code", ""), h.get("agency", ""), h.get("education", ""),
                   h.get("political", ""), h.get("grassroots_years", ""))].append(h)
        # 同机构名同城：最精准的部门级锚点。北京有「人民银行总行」和「人民银行北京市分行」两家，
        # 只按 dept_kind 取样本会把总行和省会分行混在一起。
        idx["l3exact"][(sc, h["_dir"], h.get("dept_name", ""), h.get("work_city", ""))].append(h)
        idx["l3city"][(sc, h["_dir"], kind, h.get("work_city", ""))].append(h)
        idx["l3lvl"][(sc, h["_dir"], kind, prov, h.get("org_level", ""))].append(h)
        idx["l3prov"][(sc, h["_dir"], kind, prov)].append(h)
        idx["l4"][(sc, h["_dir"], kind)].append(h)
    _idx_cache = idx
    return idx


# ── 打分 ────────────────────────────────────────────────────────────────

WEIGHTS = {"chance": 35, "value": 35, "city": 15, "fit": 15}


def _norm_inv(v, lo, hi):
    """越小越好 → 0~100。"""
    if v is None or hi is None or lo is None or hi <= lo:
        return 50.0
    return round(100.0 * (hi - v) / (hi - lo), 1)


def _english_major(profile):
    names = " ".join(profile.get("major_names") or [])
    return "英语" in names


def english_requirement(remark, profile):
    """解析备注里的英语门槛，支持「或」的多选一关系。

    2027 职位表里同一句常写成「六级500分及以上，或专八合格，或雅思6.5，或托福95」，
    只要任意一项达标就能报。旧逻辑只要看到「专八」就判 fail，
    实测把满足六级 425 的国家知识产权局岗位误杀成「不符合」。

    另有两类容易误判的写法：
      - 「大学英语6级」用阿拉伯数字，旧正则只认「六级」；
      - 「英语相关专业应通过专四/专八」只对英语专业生效，非英语专业不看这条。
    """
    if not re.search(r"(英语|CET|四级|六级|6级|4级|专四|专八|雅思|托福)", remark, re.I):
        return None
    eng = profile.get("english") or {}
    cet6 = eng.get("cet6")
    english_major = _english_major(profile)
    has_any = bool(cet6 or eng.get("cet4") or eng.get("tem8") or eng.get("tem4")
                   or eng.get("ielts") or eng.get("toefl"))

    # 「英语相关专业应通过专四/专八」只对英语专业生效；非英语专业先把这句剔掉，
    # 否则里面的「或」会被误当成整句的多选一关系（实测外交部岗位因此被判成可报）。
    scan = remark
    if not english_major and re.search(r"(英语相关专业|英语类专业)", scan):
        scan = re.sub(r"(英语相关专业|英语类专业)[^。；]*", "", scan)

    def has_data(v):
        return v not in (None, "", 0)

    alts = []      # (label, status)

    # ① 六级 / 6级：默认 425 分（710 分制）；写「100分制」的门槛按 425 折算
    m = re.search(r"(?:六级|6级|CET-?6)[^0-9]{0,12}(\d{2,3})\s*分", scan, re.I)
    if m:
        need = int(m.group(1))
        if need <= 100:
            need = 425                     # 100 分制 60 分 ≈ 710 分制 425
        if cet6 is None:
            alts.append(("六级≥%d" % need, "unknown"))
        else:
            alts.append(("六级≥%d" % need, "pass" if cet6 >= need else "fail"))
    elif re.search(r"(?:六级|6级|CET-?6)", scan, re.I):
        if cet6 is None:
            alts.append(("六级≥425", "unknown"))
        else:
            alts.append(("六级≥425", "pass" if cet6 >= 425 else "fail"))

    # ② 四级：六级过了自然满足
    if re.search(r"(?<!专业)(?:四级|4级|CET-?4)", scan, re.I):
        have = cet6 or eng.get("cet4")
        alts.append(("四级", "pass" if have else ("fail" if has_any else "unknown")))

    # ③ 专四 / 专八
    tem = re.search(r"(专八|专业八级|专业8级|专四|专业四级|专业4级)", scan)
    if tem:
        have = eng.get("tem8") or eng.get("tem4")
        alts.append((tem.group(1), "pass" if have else ("fail" if has_any else "unknown")))

    # ④ 雅思 / 托福
    m = re.search(r"雅思[^0-9]{0,8}(\d(?:\.\d)?)", scan)
    if m:
        need = float(m.group(1))
        v = eng.get("ielts")
        alts.append(("雅思≥%s" % m.group(1),
                     ("pass" if v >= need else "fail") if has_data(v)
                     else ("fail" if has_any else "unknown")))
    m = re.search(r"托福[^0-9]{0,8}(\d{2,3})", scan)
    if m:
        need = int(m.group(1))
        v = eng.get("toefl")
        alts.append(("托福≥%d" % need,
                     ("pass" if v >= need else "fail") if has_data(v)
                     else ("fail" if has_any else "unknown")))

    if not alts:
        return {"item": "英语", "need": "有英语要求",
                "you": "六级 %s" % (cet6 or "未填"), "status": "warn",
                "why": "备注提及英语，具体等级需看原文"}

    # 多个备选之间用「或」连接 → 任一项达标即可；否则按「且」逐项都要满足
    or_mode = len(alts) > 1 and (("或" in scan) or ("之一" in scan))
    sts = [s for _l, s in alts]
    if or_mode:
        status = "pass" if "pass" in sts else ("unknown" if "unknown" in sts else "fail")
    else:
        status = "fail" if "fail" in sts else ("unknown" if "unknown" in sts else "pass")

    need_txt = " 或 ".join(l for l, _s in alts) if or_mode else " + ".join(l for l, _s in alts)
    you_txt = "六级 %s" % (cet6 or "未填")
    if status == "pass":
        why = "满足其中一项门槛（%s）" % need_txt if or_mode else "已满足全部英语门槛"
    elif status == "fail":
        why = ("不满足「%s」，且没有其它替代成绩" % need_txt) if or_mode \
            else ("缺少「%s」" % need_txt)
    else:
        why = "岗位要求「%s」，画像里没有对应成绩，核实后再报" % need_txt
    return {"item": "英语", "need": need_txt, "you": you_txt,
            "status": status, "why": why}


def hard_gate(job, profile):
    """备注里的**硬门槛**——结构化列里没有、却真实一票否决。返回排除原因列表。

    为什么必须硬剔（而不只提示）：
      2027 职位表里大量税务局/人行岗位的备注写着「2027届高校毕业生」，
      结构化列「基层工作最低年限＝无限制」看起来谁都能报，实际只招应届。
      实测：若不剔，综合分 Top 10 里有 6 个是非应届根本报不了的岗位。
      `match_positions.py` 原先有意不做这层（怕误伤），但**推荐排序**不能建立在这种误差上，
      所以在这一层显式剔除，并把剔除数量统计出来给用户看。

    同时处理裸写的性别限制：国考备注惯用「…，女性，本单位不提供宿舍」这种写法，
    不带「仅限」二字，正则不能只认「限女」。
    """
    r = (job.get("remark") or "").replace(" ", "")
    out = []

    # ① 应届
    if not profile.get("fresh_graduate"):
        rk = E.parse_remark(r)
        tag, _ = E.fresh_ok(rk, profile)
        if tag.startswith("否"):
            out.append("限应届")
        elif tag.startswith("需条件"):
            out.append("非应届需条件")          # 这个不算硬剔除，但要在结果里标出来

    # ② 性别
    g = profile.get("gender")
    if g == "男":
        if "女性" in r and not re.search(r"(适合|建议|适宜|面向)女性", r):
            out.append("限女性")
    elif g == "女":
        if "男性" in r and not re.search(r"(适合|建议|适宜|面向)男性", r):
            out.append("限男性")

    # ③ 英语门槛（支持「或」多选一，专四/专八只对英语专业生效）
    er = english_requirement(r, profile)
    if er and er.get("status") == "fail":
        out.append("英语不达标")

    return out


def check_requirements(job, profile):
    """从备注里核验「结构化列看不到、却真实一票否决」的隐性条件。

    口径因单位而异（如「非应届须有2年以上国有企事业单位工作经历」并非单纯限应届），
    因此只有**能确定不满足**的项目才在 run() 里硬剔除；warn/unknown 保留并交给人判断。

    返回 [{"item","need","you","status":pass|fail|warn|unknown,"why"}]
    """
    remark = (job.get("remark") or "").replace(" ", "")
    out = []

    # ① 英语等级 —— 国考里最常见的隐性门槛，通常写在备注里
    er = english_requirement(remark, profile)
    if er:
        out.append(er)

    # ② 性别
    if re.search(r"(仅限|限)(女|女性)", remark):
        out.append({"item": "性别", "need": "限女", "you": profile.get("gender") or "未填",
                    "status": "fail" if profile.get("gender") == "男" else "unknown",
                    "why": "该岗位限女性"})
    elif re.search(r"(仅限|限)(男|男性)", remark):
        out.append({"item": "性别", "need": "限男", "you": profile.get("gender") or "未填",
                    "status": "pass" if profile.get("gender") == "男" else "unknown",
                    "why": "限男性，与画像相符" if profile.get("gender") == "男" else "该岗位限男性"})
    elif re.search(r"男性", remark) and re.search(r"(适合|建议|适宜)", remark):
        out.append({"item": "性别", "need": "建议男性", "you": profile.get("gender") or "未填",
                    "status": "pass" if profile.get("gender") == "男" else "warn",
                    "why": "备注「适合男性」，非法定限制"})

    # ③ 应届
    if re.search(r"(仅限|限|只招|面向)\s*(20\d{2}届)?\s*应届", remark) or \
            re.search(r"20\d{2}届(高校)?毕业生", remark):
        if not profile.get("fresh_graduate"):
            out.append({"item": "应届", "need": "限应届", "you": "非应届",
                        "status": "fail", "why": "备注限应届毕业生，非应届不能报"})

    # ④ 最低服务年限 —— 不淘汰，但影响流动性，必须让用户看见
    m = re.search(r"(?:最低服务年限|最低服务期|服务年限|服务期)[^0-9一二三四五六七八九十]{0,6}"
                  r"(\d{1,2})\s*年", remark)
    if m and int(m.group(1)) >= 5:
        out.append({"item": "服务期", "need": "最低 %s 年" % m.group(1), "you": "—",
                    "status": "warn", "why": "服务期内不得调动/辞职，选岗前确认能否接受"})

    # ⑤ 特殊体检/体测
    if re.search(r"(体能测评|体测|人民警察|公安机关|特殊体检标准)", remark):
        out.append({"item": "体测", "need": "需体测/特殊体检", "you": "—",
                    "status": "warn", "why": "需通过体能测评或按特殊标准体检"})

    # ⑥ 工作经历的方向性要求 —— 数量够不代表方向对，必须让人自己核
    m_wr = re.search(r"(\d+)\s*年以上[^，。；]{0,40}?(工作经历|工作经验|从业经历)", remark)
    if m_wr:
        yrs = profile.get("work_years") or profile.get("grassroots_years")
        ok_n = yrs and int(yrs) >= int(m_wr.group(1))
        out.append({"item": "工作经历", "need": m_wr.group(0)[:46],
                    "you": ("%s 年工作经验" % yrs) if yrs else "未填",
                    "status": "warn",
                    "why": ("年限够，但要确认你的经历是否属于它要求的方向（不只看年数）"
                            if ok_n else "年限可能不够，或方向不符，需核实原文")})

    return out


def run(profile, jobs=None, topn=30, opts=None):
    """全流程：硬过滤 → 挂历史分 → 挂房价/待遇 → 双维打分 → 排序。"""
    opts = opts or {}
    jobs = jobs if jobs is not None else M.load_jobs()
    hist = load_history()
    idx = build_indexes(hist)
    hist_idx = history_index()

    p = M.normalize_profile(profile)
    pdir, pdir_label = DIR.profile_direction(p)
    target_score = float(p.get("target_score") or opts.get("target_score") or 0) or None
    uc = M.resolve_classes(p)
    f = M.filter_jobs(p, jobs, uc)
    cands = f["candidates"]

    # 只看意向地区（否则 1000+ 个城市的岗位混进来，房价算不出意义）
    intent_only = opts.get("intent_only", True)
    hard_pass = len(cands)                     # 只过硬条件、还没限意向地区的数量
    if intent_only:
        want = list(p.get("preferred_cities", [])) + list(p.get("preferred_provinces", []))
        if want:
            cands = [j for j in cands if any(w and w in (j.get("work_city") or "") for w in want)]
    intent_count = len(cands)                  # 意向地区内、还没过滤备注门槛的数量

    # ── 备注硬门槛过滤（限应届 / 限性别 / 六级分数）──
    gate_stat = Counter()
    kept = []
    for j in cands:
        g = hard_gate(j, p)
        hard = [x for x in g if x != "非应届需条件"]
        if hard:
            for x in hard:
                gate_stat[x] += 1
            continue
        if "非应届需条件" in g:
            gate_stat["非应届需条件（保留，需核实原单位性质）"] += 1
        kept.append(j)

    # 备注里能确定不满足的其它要求（只要求专八、学历/专业方向不符等）同样剔除；
    # 画像没填导致 status=unknown 的保留，由界面提示「待核实」。
    kept2 = []
    for j in kept:
        fails = [x for x in check_requirements(j, p) if x.get("status") == "fail"]
        if fails:
            for x in fails:
                gate_stat["备注门槛：" + (x.get("item") or "其它")] += 1
            continue
        kept2.append(j)
    kept = kept2

    gated_out = len(cands) - len(kept)
    cands = kept

    rows = []
    for j in cands:
        h = link_history(j, hist_idx, idx, profile=p)
        fit, fit_label = DIR.fit_of(j, pdir)
        c = city_cost(j.get("work_city", ""), j.get("dept_name", ""))
        city_sc, city_why = M.score_city(j, p)
        hc = int(j.get("headcount") or 0) or 1
        try:
            ratio_n = int(str(j.get("interview_ratio", "3:1")).split(":")[0])
        except (ValueError, IndexError):
            ratio_n = 3
        rows.append({
            "job": j, "hist": h, "cost": c,
            "fit": fit, "fit_label": fit_label,
            "fit_score": DIR.FIT_SCORE.get(fit, 30.0),
            "city_score": city_sc, "city_why": city_why,
            "headcount": hc, "interview_n": ratio_n,
        })

    # ── 打分：用**组内分位数**而不是 min-max 归一化 ──
    # 理由：min-max 会被极端值压扁整个分布（实测证监岗 56 分把其余 112 个岗位全挤到低分段）；
    # 且合成分岗位与普通岗分值区间不同，必须在同组内比。
    for sc in ("normal", "mixed"):
        g = sorted([r for r in rows if r["hist"]["pred"] and r["hist"]["scheme"] == sc],
                   key=lambda r: r["hist"]["pred"])
        n = len(g)
        for i, r in enumerate(g):
            r["chance_score"] = round(100.0 * (1 - i / (n - 1)), 1) if n > 1 else 50.0
            r["chance_pct"] = round(100.0 * i / (n - 1), 1) if n > 1 else None

    g2 = sorted([r for r in rows if r["cost"]["price_income_ratio"]],
                key=lambda r: r["cost"]["price_income_ratio"])
    n2 = len(g2)
    for i, r in enumerate(g2):
        r["value_score"] = round(100.0 * (1 - i / (n2 - 1)), 1) if n2 > 1 else 50.0
        r["value_pct"] = round(100.0 * i / (n2 - 1), 1) if n2 > 1 else None

    for r in rows:
        r.setdefault("chance_score", 50.0)
        r.setdefault("chance_pct", None)
        r.setdefault("value_score", 50.0)
        r.setdefault("value_pct", None)
        r["req"] = check_requirements(r["job"], p)
        r["req_block"] = [x for x in r["req"] if x["status"] == "fail"]
        r["total"] = round(
            r["chance_score"] * WEIGHTS["chance"] / 100.0
            + r["value_score"] * WEIGHTS["value"] / 100.0
            + r["city_score"] * WEIGHTS["city"] / 100.0
            + r["fit_score"] * WEIGHTS["fit"] / 100.0
            - 8.0 * len(r["req_block"]), 1)          # 隐性门槛不满足 → 扣分并在界面标红
        if target_score and r["hist"]["pred"]:
            # 只有「普通岗（行测+申论）」才能拿目标分直接比。
            # 含专业科目岗（证监/金融监管/公安/非通用语）是百分制合成，56 分和 130 分不是同一把尺子，
            # 直接相减会得出「差 +74 分」这种荒谬结论（实测确实出现过）。
            if r["hist"].get("scheme") == "normal" and r["hist"]["pred"]:
                r["pass_margin"] = round(target_score - r["hist"]["pred"], 1)
                r["pass"] = r["pass_margin"] >= 0
            else:
                r["pass_margin"] = None
                r["pass"] = None

    rows.sort(key=lambda r: -r["total"])
    top = rows[:topn] if topn else rows          # topn=0 → 全部

    def view(r):
        j = r["job"]
        _ok, lvl, why = M.major_allowed(p, j.get("major", ""), uc)
        v = M.job_view(j, lvl, why, r["total"], None)
        v["chance_score"] = r["chance_score"]
        v["chance_pct"] = r.get("chance_pct")
        v["value_score"] = r["value_score"]
        v["value_pct"] = r.get("value_pct")
        v["city_score"] = r["city_score"]
        v["city_why"] = r["city_why"]
        v["fit"] = r["fit"]
        v["fit_label"] = r["fit_label"]
        v["fit_score"] = r["fit_score"]
        v["total"] = r["total"]
        v["hist"] = r["hist"]
        v["cost"] = r["cost"]
        v["req"] = r["req"]
        v["interview_n"] = r["interview_n"]
        v["pass_margin"] = r.get("pass_margin")
        v["pass"] = r.get("pass")
        # 方向标签 + 描述首句：同名不同方向的岗位，光看职位名分不出来
        v["direction"] = r["hist"].get("dir") or "other"
        v["direction_label"] = r["hist"].get("dir_label") or "综合/其他"
        v["desc_brief"] = DIR.describe(j)
        return v

    # 汇总：按城市
    by_city = defaultdict(lambda: {"n": 0, "headcount": 0, "preds": [], "ratios": []})
    for r in rows:
        c = r["cost"]["city"] or "未识别"
        b = by_city[c]
        b["n"] += 1
        b["headcount"] += r["headcount"]
        if r["hist"]["pred"]:
            b["preds"].append(r["hist"]["pred"])
        if r["cost"]["price_income_ratio"]:
            b["ratios"].append(r["cost"]["price_income_ratio"])
    city_sum = []
    for c, b in by_city.items():
        city_sum.append({
            "city": c, "n": b["n"], "headcount": b["headcount"],
            "pred_median": _median(b["preds"]),
            "price_income_ratio": round(sum(b["ratios"]) / len(b["ratios"]), 2) if b["ratios"] else None,
        })
    city_sum.sort(key=lambda x: -(x["n"]))

    lvl = Counter(r["hist"]["level"] for r in rows)
    return {
        "ok": True,
        "profile": p,
        "target_score": target_score,
        "classes": [{"name": k, "kw": v["kw"], "major": v["major"]}
                    for k, v in uc.items()],
        "funnel": [{"step": k.split("_", 1)[1], "count": v}
                   for k, v in sorted(f["funnel"].items())],
        "pool": {"total": len(jobs), "candidates": len(cands),
                 "hard_pass": hard_pass, "intent_count": intent_count,
                 "intent_only": intent_only,
                 "gated_out": gated_out,
                 "gate_stat": [{"reason": k, "count": v} for k, v in gate_stat.most_common()],
                 "history_rows": len(hist)},
        "weights": WEIGHTS,
        "history_coverage": [{"level": k, "label": v, "count": lvl.get(k, 0)}
                             for k, v in (("L1", "点对点（同岗位代码）"),
                                          ("L2", "同口径（部门+司局+条件）"),
                                          ("L3", "部门级（同部门同省）"),
                                          ("L4", "跨省参照（同部门全国）"),
                                          ("none", "无历史参照"))],
        "city_summary": city_sum,
        "cutoff_bench": {
            "normal": {"min": min([r["hist"]["pred"] for r in rows
                                   if r["hist"]["pred"] and r["hist"]["scheme"] == "normal"], default=None),
                       "max": max([r["hist"]["pred"] for r in rows
                                   if r["hist"]["pred"] and r["hist"]["scheme"] == "normal"], default=None)},
            "mixed": {"min": min([r["hist"]["pred"] for r in rows
                                  if r["hist"]["pred"] and r["hist"]["scheme"] == "mixed"], default=None),
                      "max": max([r["hist"]["pred"] for r in rows
                                  if r["hist"]["pred"] and r["hist"]["scheme"] == "mixed"], default=None)},
        },
        "ratio_bench": {"min": min([r["cost"]["price_income_ratio"] for r in rows
                                    if r["cost"]["price_income_ratio"]], default=None),
                        "max": max([r["cost"]["price_income_ratio"] for r in rows
                                    if r["cost"]["price_income_ratio"]], default=None)},
        "top": [view(r) for r in top],
        "all_count": len(rows),
        "kept_total": len(rows),          # 真实可报岗总数（top 只是截取后的列表）
        "shown": len(top),
    }


def main():
    profile_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "data", "gongkao", "profile.json")
    topn = int(sys.argv[2]) if len(sys.argv) > 2 else 25
    raw = json.load(open(profile_path, encoding="utf-8"))
    res = run(raw, None, topn)
    cb = res["cutoff_bench"]

    print("=" * 108)
    print("候选 %d 个（意向地区，已剔除备注硬门槛 %d 个）｜ 历史分数线 %d 条 ｜ 目标分 %s" % (
        res["all_count"], res["pool"]["gated_out"], res["pool"]["history_rows"],
        res["target_score"] or "未设"))
    if res["pool"]["gate_stat"]:
        print("剔除原因：%s" % "  ".join("%s=%d" % (x["reason"], x["count"])
                                    for x in res["pool"]["gate_stat"]))
    print("预测进面分区间  普通岗 %s~%s ｜ 含专业科目岗 %s~%s" % (
        cb["normal"]["min"], cb["normal"]["max"], cb["mixed"]["min"], cb["mixed"]["max"]))
    print("历史关联覆盖率：%s" % "  ".join(
        "%s=%d" % (x["label"], x["count"]) for x in res["history_coverage"]))
    print("=" * 108)
    print("%-3s %-5s %-30s %-12s %7s %8s %8s %5s %s" % (
        "#", "总分", "部门 / 职位", "工作地点", "预测分", "净房价比", "净结余", "招录", "备注"))
    for i, j in enumerate(res["top"], 1):
        c = j["cost"]
        flag = ""
        if j.get("pass") is True:
            flag += "✓够分 "
        elif j.get("pass") is False:
            flag += "✗差%.0f " % abs(j["pass_margin"])
        if any(x["status"] == "fail" for x in j.get("req", [])):
            flag += "✗门槛 "
        print("%-3d %-5.1f %-30s %-12s %7s %8s %8s %5d %s" % (
            i, j["total"],
            (j["dept_name"][:11] + "·" + j["position_name"])[:30],
            (c["city"] or j["work_city"])[:12],
            j["hist"]["pred"] if j["hist"]["pred"] else "—",
            c["price_income_ratio"], c["net_income"], j["headcount"], flag))

    print("\n【按城市汇总】")
    for c in res["city_summary"]:
        print("  %-8s 岗位 %3d / 招 %4d 人  预测分中位 %-6s 房价收入比 %-6s 年收入中位 %s" % (
            c["city"], c["n"], c["headcount"], c["pred_median"], c["price_income_ratio"], "—"))


if __name__ == "__main__":
    main()
