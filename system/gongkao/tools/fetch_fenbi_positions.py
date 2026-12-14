#!/usr/bin/env python3
"""抓粉笔职位库（含「过审人数」）→ data/gongkao/study/fenbi_<key>_positions.json

【为什么单独抓】
粉笔把「过审人数」公开挂在职位列表接口里（详情页反而要登录、显示 ***）：
  GET https://market-api.fenbi.com/toolkit/api/v1/pc/position/listByDepartment
      ?examId=<id>&fuzzyText=<可选职位代码>&start=<偏移>&len=<页长≤100>
这个接口纯 Python 直连可用（不需要 cookie、不需要浏览器上下文），
另一个 queryByConditions 接口会返回 453，别用。

【能拿到什么 / 拿不到什么】
拿得到：职位代码、单位、内设部门、岗位名、招录人数、**过审人数**、专业/学历/地址。
拿不到：进面分（粉笔也不公开）；往届年度职位库已下架（只留当前在招的那一届）。

【examId 从哪来】
https://m.fenbi.com/page/positions-exams 服务端渲染页里能解析出全部年度映射。
北京省考：2027=1017402 / 2026=438923 / 2025=293319 / 2024=178342 / 2023=87126
国考：    2027=967936
实测只有「当前在招」的那一届 listByDepartment 有数据，往届 total=0。

【重要口径提醒】
过审人数是**报名期实时值**，随报名进度增长；报名结束后才是终值。
落盘时会写 as_of，页面上必须标「抓取时点」，不能当最终数字用。

【详情接口：历年数据在这里】
  GET .../pc/position/detail?id=<id>&examId=<id>&positionId=<id>
注意三个参数都得带（只带 id 会回 `Optional int paramet`）。回包里有用的是：
  statisticVO.passScoreList   历年进面分，**所属系统口径**（systemValue），岗位级 positionValue 恒为 null
  statisticVO.employRatioList 历年竞争比（同上口径）
  departmentSystem            所属系统（如「监察委员会」「党委办公厅」）
  interviewRatio              面试比例
  verifyCount / viewTimes / addCount   过审 / 浏览量 / 关注数
所以「粉笔进面分」是系统级的，不能当岗位级用 —— 对比时必须写明口径。

用法：
  python tools/fetch_fenbi_positions.py                 # 默认抓 bj2027
  python tools/fetch_fenbi_positions.py --exam bj2027
  python tools/fetch_fenbi_positions.py --exam gk2027
  python tools/fetch_fenbi_positions.py --detail        # 另抓 1446 个职位详情（历年分）
  python tools/fetch_fenbi_positions.py --code 119910601  # 只抓一个职位（调试）
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
STUDY_DIR = os.path.join(ROOT, "data", "gongkao", "study")

API = ("https://market-api.fenbi.com/toolkit/api/v1/pc/position/"
       "listByDepartment?examId=%d&fuzzyText=%s&start=%d&len=%d")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 " \
     "(KHTML, like Gecko) Chrome/128.0 Safari/537.36"

# key -> (examId, 年度, 名称, 地区, 考试类型)
EXAMS = {
    "bj2027": (1017402, 2027, "2027年北京省考", "北京", "省考"),
    "bj2026": (438923, 2026, "2026年北京省考", "北京", "省考"),
    "gk2027": (967936, 2027, "2027年国考", "国考", "国考"),
}

PAGE_LEN = 100

# 本机系统级可能挂着 HTTP(S)_PROXY，粉笔是国内直连域名，走代理只会超时/502。
# 这里显式忽略环境代理，谁启动这个脚本都一样（计划任务里没地方写 env -u）。
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _get(exam_id, fuzzy, start, retry=3):
    url = API % (exam_id, urllib.parse.quote(fuzzy or ""), start, PAGE_LEN)
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Referer": "https://m.fenbi.com/page/positions",
        "Accept": "application/json",
    })
    last = None
    for i in range(retry):
        try:
            with _OPENER.open(req, timeout=25) as r:
                data = json.loads(r.read().decode("utf-8"))
            if data.get("code") != 1:
                raise RuntimeError(data.get("msg") or "粉笔接口返回 code=%s" % data.get("code"))
            return data.get("data") or {}
        except (urllib.error.URLError, OSError, ValueError, RuntimeError) as e:
            last = e
            if i < retry - 1:
                time.sleep(1.5 * (i + 1))
    raise RuntimeError("粉笔接口请求失败：%s" % last)


def _int(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 职位详情
DETAIL_API = ("https://market-api.fenbi.com/toolkit/api/v1/pc/position/detail"
              "?id=%s&examId=%d&positionId=%s")


def _ratio_num(s):
    """'9:1' -> 9.0；'--' / '' / None -> None。"""
    s = (s or "").strip()
    if ":" in s:
        a, b = s.split(":", 1)
        try:
            return round(float(a) / float(b), 1)
        except (TypeError, ValueError, ZeroDivisionError):
            return None
    try:
        return round(float(s), 1)
    except (TypeError, ValueError):
        return None


def _num(s):
    s = (s or "").strip()
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _get_detail(exam_id, pid, retry=3):
    url = DETAIL_API % (pid, exam_id, pid)
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Referer": "https://m.fenbi.com/page/position-detail/%s" % pid,
        "Accept": "application/json",
    })
    last = None
    for i in range(retry):
        try:
            with _OPENER.open(req, timeout=20) as r:
                data = json.loads(r.read().decode("utf-8"))
            if data.get("code") != 1:
                raise RuntimeError(data.get("msg") or "detail code=%s" % data.get("code"))
            return data.get("data") or {}
        except (urllib.error.URLError, OSError, ValueError, RuntimeError) as e:
            last = e
            if i < retry - 1:
                time.sleep(1.0 * (i + 1))
    raise RuntimeError(str(last))


def fetch_details(items, exam_id, workers=8):
    """并发抓每个职位的详情，只留历年那几项。返回 {positionId: {...}}。"""
    out, fail = {}, []

    def work(it):
        try:
            return it["id"], _get_detail(exam_id, it["id"])
        except Exception as e:                      # 单个失败不影响整体
            return it["id"], e

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for pid, res in ex.map(work, items):
            done += 1
            if isinstance(res, Exception):
                fail.append((pid, str(res)))
            else:
                d = res
                sv = d.get("statisticVO") or {}
                scores = {}
                for a in (sv.get("passScoreList") or []):
                    v = _num(a.get("systemValue"))
                    if v is not None:
                        scores[str(a.get("year"))] = v
                ratios = {}
                for a in (sv.get("employRatioList") or []):
                    v = _ratio_num(a.get("systemValue"))
                    if v is not None:
                        ratios[str(a.get("year"))] = v
                out[pid] = {
                    "system": (d.get("departmentSystem") or "").strip(),
                    "interview_ratio": (d.get("interviewRatio") or "").strip(),
                    "verify_count": _int(d.get("verifyCount")),
                    "views": _int(d.get("viewTimes")),
                    "follows": _int(d.get("addCount")),
                    "remark": (d.get("remark") or "").strip(),
                    "enroll_end": d.get("enrollEndTime"),
                    "sign_up_status": d.get("signUpStatus"),
                    "enroll_status": d.get("enrollStatus"),
                    "data_updated": d.get("dataUpdateTime"),
                    "sys_scores": scores,        # {"2026": 114.3, ...} 系统口径进面分
                    "sys_ratios": ratios,        # {"2026": 9.0, ...} 系统口径竞争比
                }
            if done % 200 == 0:
                print("  详情 %d/%d（失败 %d）" % (done, len(items), len(fail)))
    if fail:
        print("  ! %d 条详情抓失败，前 3 条：%s" % (len(fail), fail[:3]))
    return out


def system_stats(items):
    """按「所属系统」聚合。粉笔的历年分/竞争比本来就是系统级的，
    同一系统下不同职位应完全一致 —— 不一致说明口径变了，要显式报出来。"""
    groups = {}
    for it in items:
        sysname = it.get("system") or "（未标注）"
        g = groups.setdefault(sysname, {
            "system": sysname, "positions": 0, "headcount": 0, "approved": 0,
            "units": set(), "_scores": {}, "_ratios": {}, "_conflict": [],
        })
        g["positions"] += 1
        g["headcount"] += it.get("headcount") or 0
        g["approved"] += it.get("approved") or 0
        if it.get("department"):
            g["units"].add(it["department"])
        for y, v in (it.get("sys_scores") or {}).items():
            prev = g["_scores"].get(y)
            if prev is None:
                g["_scores"][y] = v
            elif abs(prev - v) > 0.01:
                g["_conflict"].append("%s:%s≠%s" % (y, prev, v))
        for y, v in (it.get("sys_ratios") or {}).items():
            prev = g["_ratios"].get(y)
            if prev is None:
                g["_ratios"][y] = v
            elif abs(prev - v) > 0.01:
                g["_conflict"].append("%s比:%s≠%s" % (y, prev, v))

    out = []
    for g in groups.values():
        conflicts = sorted(set(g.pop("_conflict")))
        out.append({
            "system": g["system"],
            "positions": g["positions"],
            "headcount": g["headcount"],
            "approved": g["approved"],
            "ratio": round(g["approved"] / g["headcount"], 1) if g["headcount"] else None,
            "unit_count": len(g["units"]),
            "units": sorted(g["units"]),
            "fenbi_scores": g.pop("_scores"),
            "fenbi_ratios": g.pop("_ratios"),
            "conflict": conflicts[:5],
        })
    out.sort(key=lambda x: (-x["positions"], x["system"]))
    return out


def attach_local(syslist, local_path):
    """把我们自己导入的 2024–2026 岗位级进面分按「系统 → 单位 → 岗位」卷进对照表。

    【口径核对结论】粉笔的 systemValue 实测等于「该系统当年的**最低**进面分」，
    不是平均值也不是中位数：76 组可对照的数据里，与本站最低值的中位绝对差只有 1.35 分，
    公安局 2024/2025（49.9 / 51.0）、管理委员会 2025（105.0）、市场监督管理局 2024（98.8）
    都是分毫不差。所以对比时要用本站的 **min** 去比，用中位数比会平白差出十几分。

    吻合度 gap = 粉笔值 − 本站最低值；|gap| ≤ 5 认为一致，
    超出就说明「粉笔把某些单位归到了别的系统」或当年有特殊职位 —— 页面上要标出来，不遮掩。
    """
    if not os.path.exists(local_path):
        return {"ok": False, "detail": "没有本地进面分文件：%s" % local_path}
    with open(local_path, encoding="utf-8") as f:
        d = json.load(f)
    rows = d.get("positions") or []

    by_unit = {}
    for r in rows:
        by_unit.setdefault(r.get("unit") or "", []).append(r)

    AGREE = 5.0
    agree_n = total_n = 0
    for s in syslist:
        per_year = {}
        n_pos = 0
        for u in s["units"]:
            rs = by_unit.get(u) or []
            n_pos += len(rs)
            for r in rs:
                sc = r.get("score")
                if sc is None:
                    continue
                per_year.setdefault(str(r.get("year")), []).append(float(sc))
        s["local"] = {}
        for y, arr in per_year.items():
            arr.sort()
            s["local"][y] = {
                "count": len(arr),
                "min": round(arr[0], 2),
                "median": round(arr[len(arr) // 2], 2),
                "max": round(arr[-1], 2),
            }
        s["local_positions"] = n_pos

        gap, agree = {}, {}
        for y, v in (s.get("fenbi_scores") or {}).items():
            lv = (s["local"].get(y) or {}).get("min")
            if lv is None:
                continue
            gap[y] = round(v - lv, 2)
            agree[y] = abs(v - lv) <= AGREE
            total_n += 1
            if agree[y]:
                agree_n += 1
        s["gap"] = gap
        s["agree"] = agree
        s["ok_year"] = all(agree.values()) if agree else None
    return {"ok": True, "rows": len(rows),
            "compare_n": total_n, "agree_n": agree_n,
            "agree_rate": round(agree_n / total_n, 3) if total_n else None,
            "tolerance": AGREE}


def normalize(p, exam_key):
    """把粉笔原始对象转成我们自己的字段名。"""

    def clean(s):
        return (s or "").strip()

    head = _int(p.get("employCountDesc"))
    pair = p.get("dataPair") or {}
    approved = _int(pair.get("value"))
    ratio = round(approved / head, 1) if (approved is not None and head) else None
    return {
        "id": p.get("id"),
        "code": clean(p.get("positionCode")),
        "position": clean(p.get("positionName")),
        "department": clean(p.get("department")),
        "sub_department": clean(p.get("subDepartment")),
        "headcount": head,
        "approved": approved,
        "approved_label": clean(pair.get("name")) or "过审",
        "ratio": ratio,
        "address": clean(p.get("workAddress")),
        "major": clean(p.get("major")),
        "degree": clean(p.get("majorDegree")),
        "age_raw": clean(p.get("birthday")),
        "url": "https://m.fenbi.com/page/position-detail/%s" % p.get("id"),
        "exam_key": exam_key,
    }


def fetch_all(exam_key, code=""):
    exam_id, year, name, region, etype = EXAMS[exam_key]
    first = _get(exam_id, code, 0)
    total = int(first.get("total") or 0)
    if total <= 0:
        raise SystemExit("%s（examId=%d）返回 total=0 —— 这一届职位库已下架，抓不到。"
                         % (name, exam_id))
    rows = list(first.get("positions") or [])
    start = len(rows)
    print("  %s：total=%d，首屏 %d 条" % (name, total, len(rows)))
    while start < total:
        d = _get(exam_id, code, start)
        batch = d.get("positions") or []
        if not batch:
            print("  ! start=%d 返回空，提前结束" % start)
            break
        rows.extend(batch)
        start += len(batch)
        print("  已抓 %d/%d" % (len(rows), total))
        time.sleep(0.35)                       # 别把人家接口打太狠
    return rows, total, {"exam_id": exam_id, "name": name,
                         "year": year, "region": region, "type": etype}


def build(exam_key, code="", with_detail=False, workers=8):
    raw, total, meta = fetch_all(exam_key, code)
    items = [normalize(p, exam_key) for p in raw]
    seen, uniq = set(), []
    for it in items:
        key = (it["id"], it["code"])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(it)

    # 详情：所属系统 + 历年进面分/竞争比（粉笔是系统口径）
    if with_detail and uniq:
        print("抓职位详情（%d 个，%d 线程）..." % (len(uniq), workers))
        det = fetch_details(uniq, meta["exam_id"], workers)
        for it in uniq:
            d = det.get(it["id"]) or {}
            it["system"] = d.get("system") or ""
            it["interview_ratio"] = d.get("interview_ratio") or ""
            it["views"] = d.get("views")
            it["follows"] = d.get("follows")
            it["remark"] = d.get("remark") or ""
            it["sys_scores"] = d.get("sys_scores") or {}
            it["sys_ratios"] = d.get("sys_ratios") or {}
        meta["detail_ok"] = len(det)
        meta["detail_fail"] = len(uniq) - len(det)
        if det:
            sample = next(iter(det.values()))
            meta["report_end"] = sample.get("enroll_end")
            meta["sign_up_status"] = sample.get("sign_up_status")
            meta["enroll_status"] = sample.get("enroll_status")
            meta["data_updated"] = sample.get("data_updated")

    # 按单位分组统计（页面上做「最卷单位」排行用）
    by_dept = {}
    for it in uniq:
        d = by_dept.setdefault(it["department"], {
            "department": it["department"], "positions": 0,
            "headcount": 0, "approved": 0, "_ratios": [],
        })
        d["positions"] += 1
        d["headcount"] += it["headcount"] or 0
        d["approved"] += it["approved"] or 0
        if it["ratio"] is not None:
            d["_ratios"].append(it["ratio"])
    depts = []
    for d in by_dept.values():
        rs = sorted(d.pop("_ratios"))
        d["ratio"] = round(d["approved"] / d["headcount"], 1) if d["headcount"] else None
        d["median_ratio"] = rs[len(rs) // 2] if rs else None
        depts.append(d)
    depts.sort(key=lambda x: (-(x["ratio"] or 0), x["department"]))

    ratios = sorted(it["ratio"] for it in uniq if it["ratio"] is not None)
    scored = len(ratios)
    dist = None
    if scored:
        def q(f):
            return round(ratios[min(scored - 1, int(scored * f))], 1)
        dist = {"min": round(ratios[0], 1), "p25": q(.25), "median": q(.5),
                "p75": q(.75), "p90": q(.9), "max": round(ratios[-1], 1)}

    systems, local_meta = [], None
    if with_detail:
        systems = system_stats(uniq)
        local_meta = attach_local(systems, os.path.join(STUDY_DIR, "bj_interview_scores.json"))

    return {
        "ok": True,
        "key": exam_key,
        "exam": meta,
        "source": {
            "name": "粉笔职位库",
            "api": "market-api.fenbi.com/toolkit/api/v1/pc/position/listByDepartment",
            "detail_api": "market-api.fenbi.com/toolkit/api/v1/pc/position/detail",
            "exam_id": meta["exam_id"],
            "page": "https://m.fenbi.com/page/positions?examId=%d" % meta["exam_id"],
            "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "kind": "抓取自粉笔公开职位列表接口 + 职位详情接口",
        },
        "field_note": {
            "approved": "过审人数，粉笔列表接口的 dataPair.value。"
                        "**报名期实时值**，随报名进度增长，不是最终数字。",
            "headcount": "招录人数（粉笔 employCountDesc）",
            "ratio": "过审人数 ÷ 招录人数，保留 1 位小数；招录人数缺失时为空",
            "age_raw": "粉笔 birthday 原值（年龄上限对应的出生日期），未加工",
            "sys_scores": "粉笔「历年进面分」，**所属系统口径**（systemValue）。"
                          "实测口径 = 该系统当年的**最低**进面分，不是平均/中位。"
                          "粉笔详情页岗位级 positionValue 恒为 null。",
            "sys_ratios": "粉笔「历年竞争比」，同为所属系统口径",
            "local": "本站按单位聚合的岗位进面分（来源：京考近三年进面分.xlsx）。"
                     "因为粉笔是「系统最低分」，对比列取本站 min；"
                     "gap = 粉笔值 − 本站最低值，|gap|≤5 记为一致。",
            "agree": "两套来源的吻合判定。不一致的条目多半是「同一单位在两边归到不同系统」，"
                     "不是数据错，页面照实标出来。",
        },
        "total_report": total,
        "count": len(uniq),
        "with_approved": sum(1 for it in uniq if it["approved"] is not None),
        "ratio_dist": dist,
        "departments": depts[:80],
        "department_count": len(depts),
        "systems": systems,
        "system_count": len(systems),
        "local_meta": local_meta,
        "items": uniq,
        "updated_at": time.strftime("%Y-%m-%d %H:%M"),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exam", default="bj2027", choices=sorted(EXAMS))
    ap.add_argument("--code", default="", help="只抓某个职位代码（调试用）")
    ap.add_argument("--detail", action="store_true", help="另抓职位详情（历年进面分/竞争比）")
    ap.add_argument("--workers", type=int, default=8, help="详情并发数，默认 8")
    ap.add_argument("--rebuild", action="store_true",
                    help="不联网：读已落盘的 items，重算 systems / 本地对照后重写")
    ap.add_argument("--dry", action="store_true", help="只统计不写盘")
    args = ap.parse_args()

    path = os.path.join(STUDY_DIR, "fenbi_%s_positions.json" % args.exam)

    if args.rebuild:
        if not os.path.exists(path):
            raise SystemExit("没有落盘文件可就地重建：%s" % path)
        with open(path, encoding="utf-8") as f:
            out = json.load(f)
        out["systems"] = system_stats(out.get("items") or [])
        out["system_count"] = len(out["systems"])
        out["local_meta"] = attach_local(
            out["systems"], os.path.join(STUDY_DIR, "bj_interview_scores.json"))
        print("就地重建：系统 %d 个" % out["system_count"])
    else:
        print("抓取 %s ..." % EXAMS[args.exam][2])
        out = build(args.exam, args.code, args.detail, args.workers)

    print("\n职位 %d 条（接口报 total=%s），带过审人数 %d 条"
          % (out["count"], out.get("total_report", "?"), out["with_approved"]))
    if out.get("ratio_dist"):
        d = out["ratio_dist"]
        print("报录比 中位 %.1f，p90 %.1f，最高 %.1f"
              % (d["median"], d["p90"], d["max"]))
    if out.get("departments"):
        print("最卷单位：")
        for x in out["departments"][:5]:
            print("  %-32s 岗位%3d 招%4d 过审%5d 报录比 %s"
                  % (x["department"][:32], x["positions"], x["headcount"],
                     x["approved"], x["ratio"]))
    if out.get("systems"):
        print("\n系统 %d 个，前 10（粉笔历年分 vs 本站最低分）" % out["system_count"])
        for s in out["systems"][:10]:
            fs = s.get("fenbi_scores") or {}
            lc = s.get("local") or {}
            gap = s.get("gap") or {}
            print("  %-16s 岗位%3d 招%4d 过审%5d | 粉笔 24/25/26 = %s/%s/%s"
                  " | 本站最低26 = %s | gap26 = %s"
                  % (s["system"][:16], s["positions"], s["headcount"], s["approved"],
                     fs.get("2024", "—"), fs.get("2025", "—"), fs.get("2026", "—"),
                     (lc.get("2026") or {}).get("min", "—"), gap.get("2026", "—")))
        bad = [s for s in out["systems"] if s.get("ok_year") is False]
        if bad:
            print("\n  %d 个系统与本站不一致（|gap|>5），前 3：%s"
                  % (len(bad), [(s["system"], s["gap"]) for s in bad[:3]]))
        con = [s for s in out["systems"] if s.get("conflict")]
        if con:
            print("  ! %d 个系统内部历年值不一致（同系统不同职位分值不同）" % len(con))
    if out.get("local_meta"):
        lm = out["local_meta"]
        if lm.get("ok"):
            print("  两库吻合率 %s（%d/%d，容差 ±%.0f 分）"
                  % (lm["agree_rate"], lm["agree_n"], lm["compare_n"], lm["tolerance"]))
        else:
            print("! 本地进面分没读上：%s" % lm.get("detail"))

    if args.code and not out["count"]:
        print("!! 这个职位代码没抓到数据")
        return 1
    if args.dry:
        print("\n--dry：不写盘")
        return 0

    os.makedirs(STUDY_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("\n写入 %s（%.0f KB）" % (path, os.path.getsize(path) / 1024))
    return 0


if __name__ == "__main__":
    sys.exit(main())
