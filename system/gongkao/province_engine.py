# -*- coding: utf-8 -*-
"""省考引擎：省考岗位池的加载 / 画像匹配 / 浏览。

和国考的关系
------------
国考走 `data/gongkao/import/positions.jsonl`（原表 19,426 岗，剔除 851 个参公岗后 18,575 岗）；
省考是**各省一张表**，落在 `data/gongkao/provinces/<code>.jsonl`，由
`tools/import_provinces.py` 把各省原表映射成同一套字段（另加 prov/level_raw/district）。

匹配逻辑**复用** `tools/match_positions.py` 的 filter_jobs / score_jobs —— 不是第二套算法。
省考多出来的只有两件事：
  ① 层级口径：把省考原表的「职位层级」列统一成 市级 / 区级 / 县级 / 街乡级；
  ② 岗位池按省切分，各省单独缓存（一个省的 xls 重导不影响另一个省）。
"""
import json
import os
import sys
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
PROV_DIR = os.path.join(ROOT, "data", "gongkao", "provinces")
META_PATH = os.path.join(PROV_DIR, "meta.json")
# 京考「去年这个岗位进面多少分」：职位代码每年重编，只能按「单位名 + 岗位名」跨年匹配，
# 由 tools/build_bj_prev_score.py 生成（三档：岗位级 / 单位级兜底 / 无）。
PREV_SCORE_PATH = os.path.join(ROOT, "data", "gongkao", "study", "bj_prev_score.json")
# 粉笔报录比（过审人数 ÷ 招录人数）。按职位代码对齐，2027 京考 1446/1446 全命中。
# 这是**报名期实时值**：报名没截止前天天涨，只能横向比谁更热，不是最终竞争比。
FENBI_RATIO_PATH = os.path.join(ROOT, "data", "gongkao", "study", "fenbi_bj2027_positions.json")

sys.path.insert(0, os.path.join(BASE, "tools"))
import match_positions as M                                            # noqa: E402

# 省考范围（用户指定：京津鲁苏浙）。没导入的省也列出来，前端显示「待导入」
PROVINCES = [
    {"code": "bj", "name": "北京", "short": "京考"},
    {"code": "tj", "name": "天津", "short": "津考"},
    {"code": "sd", "name": "山东", "short": "鲁考"},
    {"code": "js", "name": "江苏", "short": "苏考"},
    {"code": "zj", "name": "浙江", "short": "浙考"},
]
PROV_NAME = {p["code"]: p["name"] for p in PROVINCES}

# 层级展示顺序（粗 → 细）
LEVEL_ORDER = ["省级", "市级", "区级", "县级", "街乡级"]
LEVEL_HINT = {
    "省级": "省直机关（目前只有江苏表里有这一档）",
    "市级": "市直机关（含市级部门内设机构）",
    "区级": "区直机关",
    "县级": "县 / 县级市机关",
    "街乡级": "乡镇、街道等基层单位（北京的「乡镇街道基层」属这一档）",
}

_lock = threading.Lock()
_cache = {}          # code -> (mtime, jobs)
_prev_cache = {"mt": None, "data": None}
# 报录比查找表：view() 对每个岗位都要查一次，不能每次 stat 文件 → 60 秒 TTL
_rpt = {"map": {}, "meta": {}, "checked": 0.0}
_rpt_lock = threading.Lock()


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def meta():
    return _read_json(META_PATH, {}) or {}


def data_path(code):
    return os.path.join(PROV_DIR, "%s.jsonl" % code)


def provinces():
    """各省状态：有无数据 / 岗位数 / 层级分布 / 来源文件。

    `total` 是**剔除参公后**的可报岗位数（页面上的「北京 1146」就是这个），
    `raw_total` 保留导入时的原始条数，`cangong` 是剔掉的条数 —— 三个数放在一起，
    岗位数比导报表少的时候能一眼看出是参公被剔了，而不是以为导漏了。
    """
    m = meta()
    out = []
    for p in PROVINCES:
        info = m.get(p["code"]) or {}
        path = data_path(p["code"])
        ready = os.path.isfile(path)
        raw_total = int(info.get("total") or 0)
        jobs = load(p["code"]) if ready else []
        total = len(jobs)
        out.append({
            "code": p["code"], "name": p["name"], "short": p["short"],
            "exam": info.get("exam") or ("2027" + p["short"]),
            "ready": ready,
            "total": total,
            "raw_total": raw_total,
            "cangong": max(0, raw_total - total) if ready else 0,
            # 层级分布也要按剔除后的池子重算，否则「层级加起来 1446、总数 1146」自相矛盾
            # （meta 里存的是导入时的原始分布，是 dict；前端 provLevelRows 按 dict 取）
            "levels": ({x["level"]: x["count"] for x in level_stat(jobs, p["code"])}
                       if ready else (info.get("levels") or {})),
            "sheets": info.get("sheets") or [],
            "source": info.get("source") or "",
            "imported_at": info.get("imported_at") or "",
            "prev": _prev_meta(p["code"], jobs if ready else []),
            "ratio": _ratio_meta(p["code"], jobs if ready else []),
        })
    return out


def _prev_meta(code, jobs):
    """省考页用：去年进面分的覆盖情况（只有北京有）。

    分母用**可报池**（剔除参公后的 1146），不是原表 1446 —— 否则页面上一句
    「覆盖 80%」和表格「共 1146 岗」对不上，看着像算错了。
    """
    if code != "bj":
        return None
    d = prev_scores()
    if not d:
        return None
    items = d.get("items") or {}
    n = len(jobs)
    pos = unit = 0
    for j in jobs:
        lv = (items.get((j.get("job_code") or "").strip()) or {}).get("level")
        if lv == "position":
            pos += 1
        elif lv == "unit":
            unit += 1
    return {"year": d.get("prev_year"), "total": n, "position": pos, "unit": unit,
            "none": n - pos - unit,
            "position_rate": round(pos / n, 3) if n else 0,
            "any_rate": round((pos + unit) / n, 3) if n else 0}


def load(code):
    """读某省岗位池（按 mtime 缓存，重导后自动失效）。

    参公岗位在**读入时**就剔掉（规则见 match_positions.is_cangong）：各省表标记位置
    不统一，山东写 org_type「参公人员」、江苏塞在职位名后缀、浙江只在「其他条件」正文里。
    """
    path = data_path(code)
    if not os.path.isfile(path):
        return []
    mt = os.path.getmtime(path)
    with _lock:
        hit = _cache.get(code)
        if hit and hit[0] == mt:
            return hit[1]
    jobs = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                jobs.append(json.loads(line))
            except ValueError:
                continue
    jobs = [j for j in jobs if not M.is_cangong(j)]
    with _lock:
        _cache[code] = (mt, jobs)
    return jobs


def level_stat(jobs, code=""):
    """层级分布（只保留 LEVEL_ORDER 里认识的 + 未标注）。"""
    c = {}
    for j in jobs:
        lv = j.get("org_level") or "未标注"
        c[lv] = c.get(lv, 0) + 1
    blank_hint = ("原表没有层级列（浙江只给「职位大类」），不做推断"
                  if code == "zj" else "原表该列留空，按原文展示")
    ordered = []
    for lv in LEVEL_ORDER:
        if c.get(lv):
            ordered.append({"level": lv, "count": c[lv], "hint": LEVEL_HINT.get(lv, "")})
    for lv, n in c.items():
        if lv not in LEVEL_ORDER:
            ordered.append({"level": lv, "count": n, "hint": blank_hint})
    return ordered


def district_stat(jobs):
    c = {}
    for j in jobs:
        d = j.get("district") or ""
        if d:
            c[d] = c.get(d, 0) + 1
    return [{"district": k, "count": v} for k, v in sorted(c.items(), key=lambda x: -x[1])]


def view(job, total=None, parts=None, level=None, why=None):
    """岗位 → 前端视图（含省考额外的 prov / level_raw / district）。"""
    v = M.job_view(job, level=level, why=why, total=total, parts=parts)
    v["prov"] = job.get("prov", "")
    v["prov_name"] = job.get("prov_name", "")
    v["level_raw"] = job.get("level_raw", "")
    v["district"] = job.get("district", "")
    v["other_cond"] = job.get("other_cond", "")
    v["phone"] = job.get("phone1", "")
    v["website"] = job.get("dept_website", "")
    v["exam_id"] = job.get("exam_id", "")
    ps = prev_of(job)
    if ps:
        v["prev"] = ps
    # 报录比（北京）：approved=过审人数、ratio=过审÷招录，报名期实时值
    rp = ratio_of(job)
    if rp:
        v["ratio"] = rp.get("ratio")
        v["approved"] = rp.get("approved")
        v["ratio_headcount"] = rp.get("headcount")
        v["ratio_sys"] = rp.get("system")
    return v


def prev_scores():
    """读「去年进面分」查找表（按 mtime 缓存，391KB 不必每次重读）。"""
    if not os.path.isfile(PREV_SCORE_PATH):
        return None
    mt = os.path.getmtime(PREV_SCORE_PATH)
    with _lock:
        if _prev_cache["mt"] == mt and _prev_cache["data"] is not None:
            return _prev_cache["data"]
    try:
        with open(PREV_SCORE_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    with _lock:
        _prev_cache["mt"] = mt
        _prev_cache["data"] = data
    return data


def prev_of(job):
    """某岗位的去年进面分；只有北京有这份数据，其它省返回 None（不编）。"""
    if (job.get("prov") or "") != "bj":
        return None
    d = prev_scores()
    if not d:
        return None
    return (d.get("items") or {}).get((job.get("job_code") or "").strip())


def ratio_table():
    """粉笔报录比查找表：{职位代码: {approved, headcount, ratio, system}} + 元信息。

    口径见 `data/gongkao/study/fenbi_bj2027_positions.json` 的 field_note：
    approved 是**报名期实时过审人数**，ratio = approved ÷ headcount。
    """
    now = time.time()
    with _rpt_lock:
        if _rpt["checked"] and now - _rpt["checked"] < 60:
            return _rpt["map"], _rpt["meta"]
    m, meta = {}, {}
    if os.path.isfile(FENBI_RATIO_PATH):
        try:
            with open(FENBI_RATIO_PATH, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        for it in (data.get("items") or []):
            code = (it.get("code") or "").strip()
            if not code:
                continue
            m[code] = {
                "approved": it.get("approved"),
                "headcount": it.get("headcount"),
                "ratio": it.get("ratio"),
                "system": it.get("system") or "",
            }
        exam = data.get("exam") or {}
        src = data.get("source") or {}
        meta = {
            "exam": exam.get("name") or "",
            "fetched_at": src.get("fetched_at") or "",
            "source": "粉笔职位库",
            "total": len(m),
        }
    with _rpt_lock:
        _rpt["map"], _rpt["meta"], _rpt["checked"] = m, meta, now
    return m, meta


def ratio_of(job):
    """某岗位的粉笔报录数据；只有北京有，别的省返回 None（不编）。"""
    if (job.get("prov") or "") != "bj":
        return None
    m, _ = ratio_table()
    return m.get((job.get("job_code") or "").strip())


def _ratio_meta(code, jobs):
    """省考页用：报录比的覆盖情况与中位数（只有北京有）。

    中位数按**可报池**算（剔除参公后的 1146），不是原表 1446 —— 和页面上「共 1146 岗」对齐。
    `zero` 单独计数：报名刚开头时大量岗位还是 0 过审，中位 1.0 就是这么来的。
    """
    if code != "bj":
        return None
    m, meta = ratio_table()
    if not m:
        return None
    vals = []
    for j in jobs:
        r = m.get((j.get("job_code") or "").strip())
        if not r or r.get("ratio") is None:
            continue
        try:
            vals.append(float(r["ratio"]))
        except (TypeError, ValueError):
            continue
    if not vals:
        return None
    vals.sort()
    n = len(vals)
    med = vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2.0
    out = dict(meta)
    out.update({
        "covered": n, "pool": len(jobs),
        "median": round(med, 1), "max": round(vals[-1], 1),
        "zero": sum(1 for x in vals if x == 0),
    })
    return out


# ---------------------------------------------------------------- 匹配
def match(code, profile=None, topn=0, current_profile=None):
    """跑某省的选岗匹配。profile 为空时用传进来的当前画像兜底。"""
    jobs = load(code)
    if not jobs:
        return {"ok": False, "detail": "「%s」还没有导入职位表（先跑 tools/import_provinces.py）"
                                      % PROV_NAME.get(code, code)}
    p = profile or current_profile
    if not p:
        return {"ok": False, "detail": "尚无画像，请先在「我的画像」页填写并保存"}
    t0 = time.time()
    try:
        p = M.normalize_profile(p)
    except M.ProfileError as e:
        return {"ok": False, "detail": str(e)}

    user_classes = M.resolve_classes(p)
    f = M.filter_jobs(p, jobs, user_classes)
    candidates = f["candidates"]
    scored_all = M.score_jobs(p, candidates)          # 先对全量打分，均分/最高分才有意义

    limit = topn if topn and topn > 0 else len(scored_all)
    top = []
    for total, j, parts in scored_all[:limit]:
        _, lvl, why = M.major_allowed(p, j.get("major", ""), user_classes)
        top.append(view(j, total, parts, lvl, why))

    avg = round(sum(s[0] for s in scored_all) / len(scored_all), 1) if scored_all else 0.0
    cand_levels = level_stat(candidates, code)
    total_c = len(candidates) or 1
    for row in cand_levels:
        row["pct"] = round(100 * row["count"] / total_c, 1)

    notes = []
    # 岗位数比导入的少了，一定要说清楚为什么，否则会以为是导漏了
    raw_info = meta().get(code) or {}
    raw_total = int(raw_info.get("total") or 0)
    if raw_total and raw_total > len(jobs):
        notes.append("岗位池已剔除 %d 个「参照公务员法管理」岗位（原表 %d → %d），"
                     "参公单位是事业编制、只是按公务员法管理，不在你的报考范围内。"
                     % (raw_total - len(jobs), raw_total, len(jobs)))
    lv_raw = {j.get("level_raw") for j in jobs}
    LEVEL_NOTE = {
        "bj": "层级口径：市级机关→市级；区级机关→区级；乡镇街道基层（含艰苦边远）→街乡级。"
              "北京是直辖市，原表没有「县级」这一档。",
        "tj": "层级口径：市级机关内设/所属单位→市级；区级机关内设/所属单位→区级；街道、乡镇→街乡级。",
        "sd": "层级口径：按「公共科目笔试类别」推断 —— A类=市级机关、B类=县市区及市属基层、"
              "C类=乡镇街道（省考公告原文口径）。",
        "js": "层级口径：按「隶属关系」列 —— 省→省级、市→市级、县→县级、乡镇→街乡级。",
        "zj": "层级：浙江原表没有层级列，只有「职位大类」。仅「基层类 / 优秀村干部类」记为街乡级，"
              "省/市/县三档表中不可区分，一律留「未标注」，不猜。",
    }
    if code in LEVEL_NOTE:
        notes.append(LEVEL_NOTE[code])
    if any("应届" in (j.get("grassroots_years") or "") for j in jobs):
        n = sum(1 for j in jobs if "应届" in (j.get("grassroots_years") or ""))
        notes.append("原表「基层工作经历最低年限」列里有 %d 个岗位写的是「限应届毕业生」，"
                     "非应届画像会被直接剔除（这一列不是真的在讲年限）。" % n)
    if code == "bj":
        notes.append("「去年进面分」列来自 2026 京考逐岗位进面分，按「单位名 + 岗位名」跨年匹配"
                     "（职位代码每年重编，不能 join）：岗位级命中 39%、单位级兜底 40%（带 ~ 前缀，"
                     "是去年同单位的中位分，不是这个岗的分），其余 21% 是机构更名或新设岗位，留空不猜。")
    else:
        notes.append("省考职位表没有往年进面分数线 / 报名人数，所以只给「表内可算」的四维分"
                     "（城市契合 35 + 机会指标 30 + 学历适配 20 + 岗位属性 15），"
                     "机会指标是招录人数与进面比例的代理量，不是上岸概率。")

    res = {
        "ok": True,
        "prov": code,
        "prov_name": PROV_NAME.get(code, code),
        "exam": (meta().get(code) or {}).get("exam") or "",
        "profile": p,
        "classes": [{"name": k, "kw": v["kw"], "major": v["major"],
                     "confidence": v["confidence"]} for k, v in user_classes.items()],
        "pool": {"total": len(jobs), "raw_total": raw_total or len(jobs),
                 "cangong": max(0, (raw_total or len(jobs)) - len(jobs)),
                 "levels": level_stat(jobs, code),
                 "districts": district_stat(jobs)},
        "funnel": [{"step": k.split("_", 1)[1], "count": v}
                   for k, v in sorted(f["funnel"].items())],
        "reasons": [{"reason": k, "count": v} for k, v in f["reasons"].most_common()],
        "candidate_count": len(candidates),
        "levels": cand_levels,
        "avg_score": avg,
        "max_score": scored_all[0][0] if scored_all else 0.0,
        "top": top,
        "top_total": len(top),
        "notes": notes,
        "elapsed_ms": int((time.time() - t0) * 1000),
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        with open(last_path(code), "w", encoding="utf-8") as fh:
            json.dump({k: v for k, v in res.items() if k != "ok"}, fh, ensure_ascii=False)
    except OSError:
        pass
    return res


def last_path(code):
    return os.path.join(PROV_DIR, "last_%s.json" % code)


def last_match(code):
    d = _read_json(last_path(code))
    if not d:
        return {"ok": False, "detail": "「%s」还没有跑过匹配" % PROV_NAME.get(code, code)}
    # 缓存可能是「去年进面分」接入之前写的，读的时候补一遍，
    # 省得每加一列就得让用户重跑一次匹配（也保证进面分更新后立刻生效）。
    if code == "bj":
        rows = (prev_scores() or {}).get("items") or {}
        rmap, _ = ratio_table()
        for j in d.get("top") or []:
            ps = rows.get((j.get("job_code") or "").strip())
            if ps:
                j["prev"] = ps
            rp = rmap.get((j.get("job_code") or "").strip())
            if rp:
                j["ratio"] = rp.get("ratio")
                j["approved"] = rp.get("approved")
                j["ratio_headcount"] = rp.get("headcount")
                j["ratio_sys"] = rp.get("system")
    d["ok"] = True
    return d


# ---------------------------------------------------------------- 浏览
def browse(code, q="", level="", edu="", pol="", page=1, size=20):
    jobs = load(code)
    if not jobs:
        return {"ok": False, "detail": "「%s」还没有导入职位表" % PROV_NAME.get(code, code)}
    q = (q or "").strip().lower()
    if q:
        def hit(j):
            return any(q in (j.get(k) or "").lower() for k in
                       ("dept_name", "position_name", "agency", "major", "job_code", "district"))
        jobs = [j for j in jobs if hit(j)]
    if level:
        jobs = [j for j in jobs if (j.get("org_level") or "") == level]
    if edu:
        jobs = [j for j in jobs if (j.get("education") or "") == edu]
    if pol:
        jobs = [j for j in jobs if (j.get("political") or "") == pol]

    total = len(jobs)
    start = max(0, (page - 1) * size)
    items = [view(j) for j in jobs[start:start + size]]
    return {"ok": True, "total": total, "page": page, "size": size,
            "pages": (total + size - 1) // size, "items": items}


def job(code, uid):
    for j in load(code):
        if j.get("uid") == uid:
            return {"ok": True, "job": view(j)}
    return {"ok": False, "detail": "未找到该岗位：%s" % uid}
