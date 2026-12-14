# -*- coding: utf-8 -*-
"""事业单位引擎：公告岗位池 + 画像匹配。

事业单位公告散在人社部 / 各部委网站，一张公告一张岗位表，字段各写各的；
导入交给 tools/import_shiye.py，这里只做：
  ① 公告 / 岗位池加载（data/gongkao/shiye/<ann_id>.jsonl）
  ② 硬条件过滤 + 匹配度打分 —— **复用 tools/match_positions.py**，不另写一套算法
  ③ 把事业单位特有的「其他要求」翻译成「需确认 / 硬性不符」（户口、职称、证书、经历年限）

「待确认」不是不符：户口、职称、行业经历这类条件画像里没有对应字段，
判不了就明说，不能装作通过，也不能直接筛掉。
"""
import json
import os
import re
import sys
import time
import threading

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
SHIYE_DIR = os.path.join(ROOT, "data", "gongkao", "shiye")
ANN_PATH = os.path.join(SHIYE_DIR, "announcements.json")

sys.path.insert(0, os.path.join(BASE, "tools"))
import match_positions as M                                            # noqa: E402
import value_engine as V                                               # noqa: E402

_lock = threading.Lock()
_cache = {}          # ann_id -> (mtime, jobs)


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def announcements():
    data = _read_json(ANN_PATH, {}) or {}
    return data.get("anns") or []


def jobs_path(ann_id):
    return os.path.join(SHIYE_DIR, "%s.jsonl" % ann_id)


def load_jobs(ann_id):
    path = jobs_path(ann_id)
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return []
    with _lock:
        hit = _cache.get(ann_id)
        if hit and hit[0] == mt:
            return hit[1]
        rows = []
        try:
            with open(path, encoding="utf-8") as f:
                rows = [json.loads(l) for l in f if l.strip()]
        except (OSError, ValueError):
            rows = []
        _cache[ann_id] = (mt, rows)
        return rows


def _current_ann(ann_id=""):
    anns = announcements()
    for a in anns:
        if a.get("id") == ann_id:
            return a
    return anns[0] if anns else None


# ── 事业单位字段 → match_positions 的岗位字段 ─────────────────────────────
def _party_req(other):
    """「中共党员」写在其他要求里：带「优先」的不算硬条件。"""
    for seg in re.split(r"[。；;\n]", other or ""):
        if "中共党员" in seg or "党员" in seg:
            if "优先" in seg:
                return "不限"
            return "中共党员"
    return "不限"


def _to_job(j):
    other = j.get("other") or ""
    return {
        "uid": j["uid"], "dept_name": j["unit"],
        "position_name": "%s · %s" % (j.get("code", ""), j.get("category") or "岗位"),
        "job_code": j.get("code", ""), "org_level": j.get("level", ""),
        "exam_category": j.get("exam_cat", ""),
        "headcount": int(j.get("seats") or 0), "major": j.get("major", ""),
        "education": j.get("edu", ""), "degree": "",
        "political": _party_req(other), "grassroots_years": "无限制",
        "service_project": "", "work_city": j.get("location", ""),
        "other_cond": other, "remark": j.get("intro", ""),
        "position_attr": j.get("category", ""), "position_dist": "",
        "prof_test": "", "interview_ratio": "3:1",
        "prov": "sy", "prov_name": "事业单位", "level_raw": j.get("level", ""),
        "district": "", "phone1": j.get("phone", ""),
    }


_YEAR_NEED = re.compile(r"(\d+)\s*年(?:及)?以上")
_CERT_WORDS = ("职业资格", "资格证书", "执业证书", "专业八级", "雅思", "托福", "口译", "律师")


def _other_flags(j, p):
    """事业单位「其他要求」→ flags。status: fail 硬性不符 / confirm 需自行确认。"""
    other = j.get("other") or ""
    flags = []

    if ("应届毕业生岗位" in other or "仅限应届" in other) and not p.get("fresh_graduate"):
        flags.append({"k": "招聘对象", "status": "fail",
                      "text": "岗位注明仅限应届毕业生"})

    if "常住户口" in other:
        city = "北京" if "北京" in other else ""
        flags.append({"k": "户口", "status": "confirm",
                      "text": (city + "市常住户口") if city else "有常住户口要求"})

    m = _YEAR_NEED.search(other)
    if m and ("经历" in other or "经验" in other):
        need = int(m.group(1))
        have = int(p.get("work_years") or 0)
        if have and have < need:
            flags.append({"k": "工作经历", "status": "fail",
                          "text": "要求 %d 年以上经历，画像工作 %d 年" % (need, have)})
        else:
            flags.append({"k": "工作经历", "status": "confirm",
                          "text": "要求 %d 年以上相关经历（方向需确认）" % need})

    if "职称" in other:
        flags.append({"k": "职称", "status": "confirm",
                      "text": "十级岗要求中级及以上职称 / 相应资格" if "十级" in other
                              else "涉及职称要求"})
    if any(w in other for w in _CERT_WORDS) and "职称" not in other:
        flags.append({"k": "资格证", "status": "confirm",
                      "text": "要求相关职业资格 / 证书"})

    if "中共党员" in other and _party_req(other) == "中共党员" and \
            p.get("political") not in ("中共党员", "中共预备党员"):
        flags.append({"k": "政治面貌", "status": "fail", "text": "要求中共党员"})
    return flags


def _ann_brief(a, jobs=None):
    jobs = jobs if jobs is not None else load_jobs(a["id"])
    units = sorted({j.get("unit", "") for j in jobs if j.get("unit")})
    locs = {}
    for j in jobs:
        k = j.get("location") or "未标注"
        locs[k] = locs.get(k, 0) + 1
    return {
        "id": a["id"], "title": a.get("title", ""), "date": a.get("date", ""),
        "source": a.get("source", ""), "url": a.get("url", ""),
        "attachment": a.get("attachment", ""), "note": a.get("note", ""),
        "register_url": a.get("register_url", ""),
        "register_window": a.get("register_window", ""),
        "imported_at": a.get("imported_at", ""),
        "short": a.get("short", ""),
        "brief": a.get("brief") or [],
        "unit_count": len(units), "units": units,
        "job_count": len(jobs), "plan": sum(int(j.get("seats") or 0) for j in jobs),
        "locations": [{"name": k, "count": v} for k, v in
                      sorted(locs.items(), key=lambda kv: -kv[1])],
    }


def summary():
    anns = []
    for a in announcements():
        jobs = load_jobs(a["id"])
        brief = _ann_brief(a, jobs)
        brief["jobs"] = [_job_view(j, a) for j in jobs]
        anns.append(brief)
    return {"ok": True, "anns": anns, "current": anns[0] if anns else None}


def _cost_ref(j, ann=None):
    """同城收入参考：复用国考的 cost_model，未收录城市标 covered=False，不给假数。

    口径是「同城公务员全包」估算，不是事业单位实发工资；进面分没有对应历史数据，不在这里编。
    人行直属事业单位名称不一定带「中国人民银行」，所以按公告归属补系统名，让 1.05 系数生效。
    """
    sys_name = ""
    if "中国人民银行" in (j.get("unit") or ""):
        sys_name = "中国人民银行"
    elif ann and "中国人民银行" in (ann.get("title") or ""):
        sys_name = "中国人民银行"
    dept = ((sys_name + " ") if sys_name else "") + (j.get("unit") or "")
    try:
        c = V.city_cost(j.get("location") or "", dept)
    except (OSError, ValueError, KeyError):
        return None
    return {
        "city": c.get("city") or "", "covered": not c.get("fallback"),
        "resolve": c.get("resolve") or "",
        "income": c.get("income") or {},
        "net_income": c.get("net_income"),
        "price_income_ratio": c.get("price_income_ratio"),
        "central_sys": c.get("central_sys") or "",
        "central_factor": c.get("central_factor"),
    }


def _job_view(j, ann=None):
    return {
        "uid": j.get("uid"), "ann_id": j.get("ann_id"), "code": j.get("code"),
        "unit": j.get("unit"), "seats": int(j.get("seats") or 0),
        "total_plan": int(j.get("total_plan") or 0),
        "major": j.get("major"), "exam_cat": j.get("exam_cat"),
        "fresh": bool(j.get("fresh")), "social": bool(j.get("social")),
        "edu": j.get("edu"), "location": j.get("location"),
        "intro": j.get("intro"), "category": j.get("category"),
        "level": j.get("level"), "other": j.get("other"), "phone": j.get("phone"),
        "ann_url": j.get("ann_url"),
        "cost": _cost_ref(j, ann),
    }


def timeline_node(ann):
    """公告 → 时间线节点（结构对齐 schedules.json，server._schedule_view 直接复用）。"""
    events = ann.get("events") or []
    if not events:
        return None
    return {
        "code": "shiye",
        "name": ann.get("title") or "",
        "short": ann.get("short") or "事业单位",
        "source": {"name": "人社部 事业单位人事管理司", "url": ann.get("url") or ""},
        "links": ([{"name": "报名入口", "kind": "register",
                    "url": ann["register_url"],
                    "note": "人社部事业单位公开招聘服务平台"}]
                  if ann.get("register_url") else []),
        "events": events,
    }


def _object_ok(j, p):
    """招聘对象 + 其他要求里的硬性排除。"""
    fresh, social = bool(j.get("fresh")), bool(j.get("social"))
    if not fresh and not social:
        return False, "招聘对象未标注"
    if not p.get("fresh_graduate") and not social:
        return False, "仅限应届毕业生"
    if p.get("fresh_graduate") and not fresh:
        return False, "仅面向社会人员"
    return True, ""


def match(profile, ann_id="", topn=0):
    ann = _current_ann(ann_id)
    if not ann:
        return {"ok": False, "detail": "还没有导入事业单位公告（先跑 tools/import_shiye.py）"}
    jobs = load_jobs(ann["id"])
    p = M.normalize_profile(profile or {})

    reasons = {}
    obj_ok = []
    for j in jobs:
        ok, why = _object_ok(j, p)
        if not ok:
            reasons[why] = reasons.get(why, 0) + 1
            continue
        obj_ok.append(j)

    uc = M.resolve_classes(p)
    f = M.filter_jobs(p, [_to_job(j) for j in obj_ok], uc)
    for k, v in f["reasons"].items():
        reasons[k] = reasons.get(k, 0) + v

    by_uid = {j["uid"]: j for j in jobs}
    scored = M.score_jobs(p, f["candidates"])
    items, dropped = [], 0
    for total, mj, parts in scored:
        sj = by_uid[mj["uid"]]
        flags = _other_flags(sj, p)
        if any(x["status"] == "fail" for x in flags):
            dropped += 1
            reasons["其他条件不符"] = reasons.get("其他条件不符", 0) + 1
            continue
        _, level, why = M.major_allowed(p, mj.get("major", ""), uc)
        view = M.job_view(mj, level, why, total, parts)
        view.update(_job_view(sj, ann))
        view["flags"] = flags
        view["needs_confirm"] = len([x for x in flags if x["status"] == "confirm"])
        view["total"] = total
        view["match_level"] = level
        view["match_why"] = why
        view["parts"] = parts
        items.append(view)

    items.sort(key=lambda x: -x["total"])
    if topn:
        shown = items[:topn]
    else:
        shown = items
    avg = round(sum(x["total"] for x in items) / len(items), 1) if items else 0
    return {
        "ok": True,
        "at": time.strftime("%Y-%m-%d %H:%M"),
        "ann": _ann_brief(ann, jobs),
        "profile": {"name": p.get("name"), "education": p.get("education"),
                    "degree": p.get("degree"), "political": p.get("political"),
                    "major_names": p.get("major_names"),
                    "fresh_graduate": bool(p.get("fresh_graduate")),
                    "work_years": p.get("work_years"),
                    "preferred_cities": p.get("preferred_cities")},
        "pool": {"total": len(jobs), "units": len({j.get("unit") for j in jobs}),
                 "plan": sum(int(j.get("seats") or 0) for j in jobs),
                 "object_ok": len(obj_ok)},
        "candidate_count": len(items),
        "avg_score": avg,
        "max_score": items[0]["total"] if items else 0,
        "reasons": reasons,
        "classes": [{"name": k, "kw": v["kw"], "major": v["major"],
                     "confidence": v["confidence"]} for k, v in uc.items()],
        "items": shown,
    }


def job_view(uid):
    for a in announcements():
        for j in load_jobs(a["id"]):
            if j.get("uid") == uid:
                v = _job_view(j, a)
                v["flags"] = []
                return {"ok": True, "job": v}
    return {"ok": False, "detail": "岗位不存在"}
