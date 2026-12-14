# -*- coding: utf-8 -*-
"""备考模块数据层：资料库 / 刷题 / 错题本 / 学习计划 / 学习统计。

- 只读 sync_study.py 产出的 materials.jsonl / questions.jsonl
- 学习状态写 data/gongkao/study/state.json（答题记录 / 错题 / 已读 / 计划）
- 同步任务走子进程，避免阻塞 HTTP 服务；进度由 sync.log 尾部给出
"""
import glob
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))          # system/gongkao
ROOT = os.path.dirname(os.path.dirname(BASE))              # gongzuotai
STUDY_DIR = os.path.join(ROOT, "data", "gongkao", "study")
MATERIALS_PATH = os.path.join(STUDY_DIR, "materials.jsonl")
QUESTIONS_PATH = os.path.join(STUDY_DIR, "questions.jsonl")
STATE_PATH = os.path.join(STUDY_DIR, "state.json")
META_PATH = os.path.join(STUDY_DIR, "sync_meta.json")
LOG_PATH = os.path.join(STUDY_DIR, "sync.log")
SCORELINES_PATH = os.path.join(STUDY_DIR, "bj_scorelines.json")
BJ_SCORES_PATH = os.path.join(STUDY_DIR, "bj_interview_scores.json")
GK_SCORES_PATH = os.path.join(ROOT, "data", "gongkao", "import", "gk_interview_2026.json")
FENBI_BJ_PATH = os.path.join(STUDY_DIR, "fenbi_bj2027_positions.json")

_lock = threading.RLock()
_cache = {"materials": (None, []), "questions": (None, []), "state": (None, {})}

ANSWER_KEEP = 5000

SYNC = {
    "running": False,
    "started_at": "",
    "finished_at": "",
    "exit_code": None,
    "args": "",
}


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def _read_jsonl(path):
    rows = []
    if not os.path.isfile(path):
        return rows
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    return rows


def _rows(kind, path):
    mt = _mtime(path)
    cached_mt, rows = _cache[kind]
    if cached_mt == mt and mt is not None:
        return rows
    rows = _read_jsonl(path)
    _cache[kind] = (mt, rows)
    return rows


def materials():
    return _rows("materials", MATERIALS_PATH)


def questions():
    """真题按「卷 + 题干」去重：同一套卷被两个来源各收一份时，只留信息最全的那条。"""
    rows = _rows("questions", QUESTIONS_PATH)
    key = (_mtime(QUESTIONS_PATH), len(rows))
    cached_key, deduped = _cache.get("questions_dedup", (None, None))
    if cached_key == key and deduped is not None:
        return deduped
    out, pos = [], {}
    for q in rows:
        stem = re.sub(r"\s+", "", q.get("stem") or "")
        if len(stem) < 8:
            out.append(q)
            continue
        k = (q.get("paper") or "", stem[:80])
        idx = pos.get(k)
        if idx is None:
            pos[k] = len(out)
            out.append(q)
            continue
        score = (len(q.get("explanation") or ""), len(q.get("options") or []),
                 1 if str(q.get("id") or "").startswith("bjzt:") else 0)
        prev = out[idx]
        pscore = (len(prev.get("explanation") or ""), len(prev.get("options") or []),
                  1 if str(prev.get("id") or "").startswith("bjzt:") else 0)
        if score > pscore:
            out[idx] = q
    _cache["questions_dedup"] = (key, out)
    return out


def bank_index():
    """题库索引：题型详情要把全部真题按考点归类，只给轻量字段。"""
    items = []
    for q in questions():
        if not q.get("usable", True):
            continue
        mod = (q.get("module") or "").strip()
        if not mod:
            continue
        kn = q.get("knowledge") or ""
        if isinstance(kn, list):
            kn = "、".join([x for x in kn if x])
        items.append({
            "id": q.get("id"), "module": mod, "kp": str(kn).strip(),
            "year": str(q.get("year") or ""), "region": q.get("region") or "",
            "paper": q.get("paper") or "",
        })
    return {"ok": True, "items": items, "total": len(items)}


def bank_question(qid):
    """题型详情里点开一道题库真题：带答案和解析，只读参考用。"""
    for q in questions():
        if q.get("id") != qid or not q.get("usable", True):
            continue
        item = _public_question(q)
        item["answer"] = q.get("answer") or ""
        item["explanation"] = q.get("explanation") or ""
        return {"ok": True, "question": item}
    return {"ok": False, "detail": "题目不存在或已下架"}


# ---------------------------------------------------------------- 真题套卷

ZT_PDF_DIR = os.path.join(STUDY_DIR, "zhenti_pdf")
ZT_IMG_DIR = os.path.join(STUDY_DIR, "zhenti_imgs")
ZT_ATTEMPT_DIR = os.path.join(STUDY_DIR, "zhenti_attempts")
FORECAST_PATH = os.path.join(STUDY_DIR, "forecast.json")

# 一套真题里各模块的先后顺序（按卷面）；个别省份还有科学推理 / 时间排序
_ZT_MODULE_ORDER = ["政治理论", "常识判断", "言语理解与表达", "数量关系",
                    "判断推理", "科学推理", "时间排序", "资料分析"]
# 省考地区的展示顺序：常看的放前面，其余按题量兜底
_ZT_REGION_ORDER = ["北京", "上海", "江苏", "浙江", "山东", "广东", "四川",
                    "安徽", "福建", "天津", "重庆", "湖北", "湖南", "河南",
                    "河北", "山西", "陕西", "辽宁", "吉林", "黑龙江", "江西",
                    "广西", "贵州", "云南", "甘肃", "青海", "内蒙古", "新疆",
                    "海南", "宁夏", "西藏", "深圳市考", "广州市考", "选调", "政法干警"]

_ZT_CACHE = {"key": None, "data": None}

# 试卷类型：从卷名里认（国考分副省/地市/行政执法；省考分 A/B/C 类、县乡卷等）
_ZT_PTYPE_RULES = [
    ("副省级", ["副省级", "副省"]),
    ("地市级", ["地市级", "地市"]),
    ("行政执法", ["行政执法"]),
    ("选调生", ["选调"]),
    ("A类", ["（A类）", "(A类)", "A类"]),
    ("B类", ["（B类）", "(B类)", "B类"]),
    ("C类", ["（C类）", "(C类)", "C类"]),
    ("区级及以上", ["区级及以上"]),
    ("乡镇卷", ["乡镇卷", "乡镇"]),
    ("县乡卷", ["县乡卷"]),
    ("县级卷", ["县级卷"]),
    ("省市卷", ["省市卷"]),
    ("统考", ["统考"]),
    ("联考", ["联考"]),
]


def _zt_ptype(name):
    for label, keys in _ZT_PTYPE_RULES:
        for k in keys:
            if k in name:
                return label
    return ""


def _zt_rank(name):
    try:
        return _ZT_MODULE_ORDER.index(name)
    except ValueError:
        return 99


def _zt_region_rank(name):
    try:
        return _ZT_REGION_ORDER.index(name)
    except ValueError:
        return 99


def _zhenti_index():
    """把题库按「套卷」归堆：同一张卷的题分散在各模块文件里，要用卷名重组。"""
    mt = _mtime(QUESTIONS_PATH)
    if _ZT_CACHE["key"] == mt and _ZT_CACHE["data"] is not None:
        return _ZT_CACHE["data"]
    groups = {}
    for q in questions():
        if not q.get("usable", True):
            continue
        paper = (q.get("paper") or "").strip()
        if not paper or not (q.get("stem") or "").strip():
            continue
        region = q.get("region") or "其他"
        g = groups.get((region, paper))
        if not g:
            g = groups[(region, paper)] = {
                "region": region, "name": paper,
                "year": str(q.get("year") or ""), "items": [],
            }
        g["items"].append(q)

    papers = []
    for g in groups.values():
        # 卷面顺序：先按模块，再按模块内的题号（id 尾部的 #N）
        items = sorted(g["items"], key=lambda q: (
            _zt_rank((q.get("module") or "").strip()),
            int(re.sub(r"\D", "", (q.get("id") or "").rsplit("#", 1)[-1]) or 0)))
        mods = {}
        for q in items:
            mod = (q.get("module") or "").strip() or "其他"
            mods[mod] = mods.get(mod, 0) + 1
        # 早期从粉笔只拉了数量关系 / 资料分析，这些卷只是「部分题」；
        # 完整卷来自开源真题库（2026）与京考真题库，标记出来，别让人误以为是整套。
        missing = [m for m in ["政治理论", "常识判断", "言语理解与表达",
                               "数量关系", "判断推理", "资料分析"] if m not in mods]
        full = len(items) >= 80 and (len(mods) >= 4 or "行测" in mods)
        pid = "zt_" + hashlib.md5(
            ("%s|%s" % (g["region"], g["name"])).encode("utf-8")).hexdigest()[:12]
        papers.append({
            "id": pid, "name": g["name"], "region": g["region"], "year": g["year"],
            "questionCount": len(items), "full": full, "missing": missing,
            "ptype": _zt_ptype(g["name"]),
            "modules": [{"name": k, "count": v} for k, v in
                        sorted(mods.items(), key=lambda kv: _zt_rank(kv[0]))],
            "_items": items,
        })
    # 同一年里完整卷排前面，方便先看能整套做的
    papers.sort(key=lambda p: (-int(p["year"] or 0), not p["full"],
                               -p["questionCount"], p["name"]))

    gk = [p for p in papers if p["region"] == "国考"]
    sk = {}
    for p in papers:
        if p["region"] != "国考":
            sk.setdefault(p["region"], []).append(p)
    sk_groups = [{
        "key": region, "label": region, "papers": ps,
        "count": len(ps), "questionCount": sum(x["questionCount"] for x in ps),
        "fullCount": sum(1 for x in ps if x["full"]),
    } for region, ps in sk.items()]
    sk_groups.sort(key=lambda x: (_zt_region_rank(x["key"]), -x["questionCount"]))

    data = {
        "gk": gk, "sk": sk_groups,
        "by_id": {p["id"]: p for p in papers},
        "total": len(papers),
        "full": sum(1 for p in papers if p["full"]),
        "questionCount": sum(p["questionCount"] for p in papers),
    }
    _ZT_CACHE["key"] = mt
    _ZT_CACHE["data"] = data
    return data


def zhenti_pdfs():
    """真题原卷 PDF（图推原图 / 排版对照），索引写在 zhenti_pdf/index.json。"""
    try:
        with open(os.path.join(ZT_PDF_DIR, "index.json"), encoding="utf-8") as f:
            items = json.load(f)
    except (OSError, ValueError):
        return []
    out = []
    for it in items or []:
        name = it.get("file") or ""
        path = os.path.join(ZT_PDF_DIR, name)
        if not name or not os.path.isfile(path):
            continue
        out.append({
            "file": name, "title": it.get("title") or name,
            "region": it.get("region") or "", "pages": it.get("pages"),
            "subjects": it.get("subjects") or ["xingce", "shenlun"],
            "note": it.get("note") or "", "size": os.path.getsize(path),
        })
    return out


def forecast():
    """考前预测：考点清单 + 模拟题，数据维护在 forecast.json。"""
    try:
        with open(FORECAST_PATH, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {"ok": False, "detail": "预测数据未生成"}
    raw["ok"] = True
    return raw


def _zt_brief(p):
    return {k: v for k, v in p.items() if k not in ("_items", "_questions")}


_AT_CACHE = {"key": None, "items": []}


def zhenti_attempts():
    """个人作答卷：用户上传的真题 + 本人答案 + 评分 + 逐题拆解。"""
    files = sorted(glob.glob(os.path.join(ZT_ATTEMPT_DIR, "*.json")))
    key = tuple((p, os.path.getmtime(p)) for p in files)
    if _AT_CACHE["key"] == key:
        return _AT_CACHE["items"]
    out = []
    for p in files:
        try:
            with open(p, encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            continue
        qs = raw.get("questions") or []
        if not qs:
            continue
        mods = {}
        for q in qs:
            k = q.get("module") or "其他"
            mods[k] = mods.get(k, 0) + 1
        out.append({
            "id": raw.get("id") or os.path.basename(p)[:-5],
            "name": raw.get("name") or os.path.basename(p),
            "region": raw.get("region") or "其他",
            "year": str(raw.get("year") or ""),
            "ptype": raw.get("ptype") or "",
            "questionCount": len(qs), "full": True, "missing": [],
            "modules": [{"name": k, "count": v} for k, v in mods.items()],
            "score": raw.get("score") or {},
            "source": raw.get("source") or "",
            "answersSource": raw.get("answersSource") or "",
            "attempt": True,
            "_questions": qs,
        })
    out.sort(key=lambda a: (-int(a["year"] or 0), a["name"]))
    _AT_CACHE["key"] = key
    _AT_CACHE["items"] = out
    return out


def _zt_pack(ps):
    ps = sorted(ps, key=lambda p: (-int(p.get("year") or 0), not p.get("full"),
                                   -p.get("questionCount", 0), p.get("name") or ""))
    return {
        "papers": ps, "count": len(ps),
        "fullCount": sum(1 for x in ps if x.get("full")),
        "questionCount": sum(x.get("questionCount") or 0 for x in ps),
    }


def list_zhenti():
    d = _zhenti_index()
    ats = zhenti_attempts()
    gk = _zt_pack([_zt_brief(p) for p in d["gk"]] +
                  [_zt_brief(a) for a in ats if a["region"] == "国考"])
    sk_map = {g["key"]: [_zt_brief(p) for p in g["papers"]] for g in d["sk"]}
    for a in ats:
        if a["region"] != "国考":
            sk_map.setdefault(a["region"], []).append(_zt_brief(a))
    sk_groups = []
    for k, ps in sk_map.items():
        packed = _zt_pack(ps)
        packed.update({"key": k, "label": k})
        sk_groups.append(packed)
    sk_groups.sort(key=lambda x: (_zt_region_rank(x["key"]), -x["questionCount"]))
    total = gk["count"] + sum(g["count"] for g in sk_groups)
    return {
        "ok": True, "total": total,
        "full": gk["fullCount"] + sum(g["fullCount"] for g in sk_groups),
        "questionCount": gk["questionCount"] + sum(g["questionCount"] for g in sk_groups),
        "pdfs": zhenti_pdfs(),
        "gk": {"label": "国考", "papers": gk["papers"], "count": gk["count"],
               "fullCount": gk["fullCount"], "questionCount": gk["questionCount"]},
        "sk": sk_groups,
    }


def get_zhenti_paper(pid):
    for a in zhenti_attempts():
        if a["id"] != pid:
            continue
        qs = []
        for i, q in enumerate(a["_questions"], 1):
            qs.append({
                "id": q.get("id") or ("at:%s:%s" % (pid, q.get("index") or i)),
                "index": q.get("index") or i,
                "module": q.get("module") or "", "knowledge": "",
                "material": q.get("material") or "", "stem": q.get("stem") or "",
                "options": q.get("options") or [], "answer": q.get("answer") or "",
                "explanation": q.get("explanation") or "",
                "tip": q.get("tip") or "", "userAnswer": q.get("userAnswer") or "",
                "correct": q.get("correct"), "graded": q.get("graded", True),
                "imgs": q.get("imgs") or [], "source_url": "",
            })
        return {"ok": True, "paper": _zt_brief(a), "questions": qs, "attempt": True}

    p = _zhenti_index()["by_id"].get(pid)
    if not p:
        return {"ok": False, "detail": "套卷不存在"}
    qs = []
    for i, q in enumerate(p["_items"], 1):
        kn = q.get("knowledge") or ""
        if isinstance(kn, list):
            kn = "、".join([x for x in kn if x])
        qs.append({
            "id": q.get("id"), "index": i,
            "module": q.get("module") or "", "knowledge": str(kn).strip(),
            "material": q.get("material") or "", "stem": _fill_images(q),
            "options": q.get("options") or [], "answer": q.get("answer") or "",
            "explanation": q.get("explanation") or "",
            "source_url": q.get("source_url") or "",
        })
    return {"ok": True, "paper": _zt_brief(p), "questions": qs}


# ---------------------------------------------------------------- 申论真题套卷

SHENLUN_DIR = os.path.join(ROOT, "data", "gongkao", "shenlun")
SHENLUN_PAPERS_PATH = os.path.join(SHENLUN_DIR, "papers.json")
SHENLUN_QUESTIONS_PATH = os.path.join(SHENLUN_DIR, "questions.jsonl")
_SL_ZT_CACHE = {"key": None, "data": None}


def _shenlun_zhenti_index():
    """申论真题：papers.json 是卷子清单，questions.jsonl 是逐题材料 + 参考答案。"""
    key = (_mtime(SHENLUN_PAPERS_PATH), _mtime(SHENLUN_QUESTIONS_PATH))
    if _SL_ZT_CACHE["key"] == key and _SL_ZT_CACHE["data"] is not None:
        return _SL_ZT_CACHE["data"]
    try:
        with open(SHENLUN_PAPERS_PATH, encoding="utf-8") as f:
            raw = json.load(f).get("papers") or []
    except (OSError, ValueError):
        raw = []
    counts = {}
    for q in _read_jsonl(SHENLUN_QUESTIONS_PATH):
        pid = q.get("paper_id")
        if pid:
            counts[pid] = counts.get(pid, 0) + 1

    papers = []
    for p in raw:
        pid = p.get("id")
        n = counts.get(pid, 0)
        if not pid or not n:
            continue
        papers.append({
            "id": pid, "name": p.get("title") or pid,
            "region": p.get("area") or "其他", "year": str(p.get("year") or ""),
            "questionCount": n, "full": True, "missing": [],
            "ptype": p.get("paper_type") or "",
            "hasAnswer": bool(p.get("has_answer")),
            "sourceUrl": p.get("source_url") or "",
            "modules": [{"name": "申论", "count": n}],
        })
    papers.sort(key=lambda p: (-int(p["year"] or 0), p["name"]))

    gk = [p for p in papers if p["region"] == "国考"]
    sk = {}
    for p in papers:
        if p["region"] != "国考":
            sk.setdefault(p["region"], []).append(p)
    sk_groups = [{
        "key": region, "label": region, "papers": ps,
        "count": len(ps), "fullCount": len(ps),
        "questionCount": sum(x["questionCount"] for x in ps),
    } for region, ps in sk.items()]
    sk_groups.sort(key=lambda x: (_zt_region_rank(x["key"]), -x["questionCount"]))

    data = {
        "gk": gk, "sk": sk_groups,
        "by_id": {p["id"]: p for p in papers},
        "total": len(papers), "full": len(papers),
        "questionCount": sum(p["questionCount"] for p in papers),
    }
    _SL_ZT_CACHE["key"] = key
    _SL_ZT_CACHE["data"] = data
    return data


def list_shenlun_zhenti():
    d = _shenlun_zhenti_index()
    return {
        "ok": True, "total": d["total"], "full": d["full"],
        "questionCount": d["questionCount"], "pdfs": zhenti_pdfs(),
        "gk": {"label": "国考", "papers": d["gk"], "count": len(d["gk"]),
               "fullCount": len(d["gk"]),
               "questionCount": sum(p["questionCount"] for p in d["gk"])},
        "sk": [{"key": g["key"], "label": g["label"], "count": g["count"],
                "fullCount": g["fullCount"], "questionCount": g["questionCount"],
                "papers": g["papers"]} for g in d["sk"]],
    }


def get_shenlun_zhenti_paper(pid):
    p = _shenlun_zhenti_index()["by_id"].get(pid)
    if not p:
        return {"ok": False, "detail": "申论套卷不存在"}
    qs = []
    for q in _read_jsonl(SHENLUN_QUESTIONS_PATH):
        if q.get("paper_id") != pid:
            continue
        qs.append({
            "no": str(q.get("no") or ""),
            "type": q.get("type") or "",
            "stem": q.get("stem") or "",
            "requirement": q.get("requirement") or "",
            "material": q.get("materials") or "",
            "answer": q.get("answer") or "",
            "answerNote": q.get("answer_note") or "",
            "chars": q.get("chars") or "",
        })
    qs.sort(key=lambda x: int(re.sub(r"\D", "", x["no"]) or 0))
    return {"ok": True, "paper": p, "questions": qs}


# ---------------------------------------------------------------- 模考套卷

MOCK_GLOB = os.path.join(STUDY_DIR, "mock_*.json")
_mock_cache = {"key": None, "items": []}

# 各模块的提分目标正确率（国考副省级量级，用于算提升空间）
MOCK_TARGETS = {
    "政治理论": 70, "常识判断": 55, "言语理解与表达": 75,
    "数量关系": 45, "判断推理": 70, "资料分析": 70,
}

MOCK_TIPS = {
    "政治理论": "每天 10 分钟过时政与新思想高频表述，重点记会议、文件、提法，不要通篇背诵。",
    "常识判断": "放弃面面俱到，主抓法律、科技、地理高频点；每天 10 题速刷，不会就猜，控制在 8 分钟内。",
    "言语理解与表达": "逻辑填空建高频词本（易混词、搭配、感情色彩）；片段阅读先练结构划分再选答案，15 题限时 15 分钟。",
    "数量关系": "只攻工程、行程、经济利润、排列组合四类基础题；考场先扫一遍挑 6-8 道会做的，其余统一蒙。",
    "判断推理": "图形推理按规律清单过一遍（位置/样式/数量/属性）；定义判断抓主体+条件；加强削弱练力度比较。",
    "资料分析": "背熟增长、比重、平均数、倍数四组公式；每天 2 篇限时 12 分钟，练截位直除与估算。",
}


def _mock_files():
    return sorted(glob.glob(MOCK_GLOB))


def _mock_key():
    key = []
    for p in _mock_files():
        try:
            key.append((p, os.path.getmtime(p)))
        except OSError:
            continue
    return tuple(key)


def mock_papers():
    """读取所有 mock_*.json，补齐前端需要的统一字段。"""
    key = _mock_key()
    if _mock_cache["key"] == key:
        return _mock_cache["items"]
    items = []
    for p in _mock_files():
        try:
            with open(p, encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            continue
        mid = ("jam_%s" % raw["jamId"]) if raw.get("jamId") else str(raw.get("exerciseId") or "")
        if not mid:
            continue
        name = raw.get("name") or raw.get("jamName") or os.path.basename(p)
        qs = raw.get("questions") or []
        for q in qs:
            q["id"] = "mock:%s:%s" % (mid, q.get("qid"))
            q["paper"] = name
            q["year"] = "模考"
            q["region"] = ""
            if isinstance(q.get("knowledge"), list):
                q["knowledge"] = "、".join([k for k in q["knowledge"] if k])
        raw["_id"] = mid
        raw["_name"] = name
        raw["_questions"] = qs
        items.append(raw)
    items.sort(key=lambda x: x.get("createdTime") or 0, reverse=True)
    _mock_cache["key"] = key
    _mock_cache["items"] = items
    return items


def _mock_brief(raw):
    qs = raw.get("_questions") or []
    correct = sum(1 for q in qs if q.get("correct") is True)
    # 官方按模块给出的全场平均得分，用来判断「这块是真差还是题难」
    avg_ch = (raw.get("jamStat") or {}).get("avgChapterScore") or []
    mods = []
    for i, ch in enumerate(raw.get("chapters") or []):
        n = ch.get("questionCount") or 0
        c = ch.get("correctCount") or 0
        mine = ch.get("accurateScore")
        if mine is None:
            mine = ch.get("score")
        mods.append({
            "name": ch.get("name") or "", "questionCount": n, "correctCount": c,
            "accuracy": round(c * 100 / n) if n else 0,
            "presetScore": ch.get("presetScore") or 0,
            "elapsedTime": ch.get("elapsedTime") or 0,
            # 预设时限和每题秒数一起带上：模块卡里要直接看「这块是不是拖时间」
            "presetTime": ch.get("presetTime") or 0,
            "perQuestion": round((ch.get("elapsedTime") or 0) / n) if n else 0,
            "myScore": round(mine, 1) if isinstance(mine, (int, float)) else None,
            "avgScore": round(avg_ch[i], 1) if i < len(avg_ch) else None,
        })
    created = raw.get("createdTime") or 0
    stat = raw.get("jamStat") or {}
    pos = raw.get("position") or {}
    return {
        "id": raw["_id"], "name": raw["_name"],
        "jamId": raw.get("jamId"), "exerciseId": raw.get("exerciseId"),
        "score": raw.get("score"), "fullMark": raw.get("fullMark") or 100,
        "correctCount": correct, "questionCount": len(qs),
        "elapsedTime": raw.get("elapsedTime"), "presetTime": raw.get("presetTime"),
        "scoreRank": raw.get("scoreRank"),
        "totalUser": stat.get("totalUser"), "avgScore": stat.get("avgScore"),
        "highestScore": stat.get("highestScore"),
        "rank": pos.get("rank"), "rankTotal": pos.get("total"),
        "createdTime": created,
        "date": time.strftime("%Y-%m-%d", time.localtime(created / 1000)) if created else "",
        "modules": mods,
    }


def list_mocks():
    items = [_mock_brief(m) for m in mock_papers()]
    latest = items[0] if items else None
    return {"ok": True, "items": items, "total": len(items), "latest": latest}


def _stem_brief(s, n=120):
    """题干预览：压成一行并截断，模考归纳列表只用来认题，不展示完整材料。"""
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[:n] + "…"


def type_overview():
    """全部模块：按套次列出题目 + 按模块/考点汇总题数（「题型归纳」tab 用）。"""
    modules = ["判断推理", "言语理解与表达", "数量关系", "资料分析", "常识判断", "政治理论"]
    groups, by_type, by_module = [], {}, {}
    for raw in mock_papers():
        brief = _mock_brief(raw)
        qs = []
        for q in raw["_questions"]:
            mod = (q.get("module") or "").strip()
            if not mod:
                continue
            kn = q.get("knowledge") or ""
            if isinstance(kn, list):
                kn = "、".join([x for x in kn if x])
            kn = str(kn).strip()
            by_type.setdefault(mod, {})
            label = kn or "其他"
            by_type[mod][label] = by_type[mod].get(label, 0) + 1
            by_module[mod] = by_module.get(mod, 0) + 1
            qs.append({
                "id": q.get("id"), "index": q.get("index"), "module": mod, "kp": kn,
                "stem": _stem_brief(q.get("stem")),
                "answer": q.get("answer"), "userAnswer": q.get("userAnswer"),
                "correct": bool(q.get("correct")),
                "correctAnswer": q.get("answer"),
            })
        if qs:
            groups.append({"id": brief["id"], "name": brief["name"],
                           "date": brief.get("date"), "questions": qs})
    order = {n: i for i, n in enumerate(modules)}
    mods = [{"name": k, "total": v}
            for k, v in sorted(by_module.items(), key=lambda kv: order.get(kv[0], 99))]
    return {"ok": True, "groups": groups, "total": sum(by_module.values()),
            "modules": mods, "byModule": by_type}



def _mock_by_id(mid):
    for m in mock_papers():
        if m["_id"] == mid:
            return m
    return None


def get_mock(mid):
    raw = _mock_by_id(mid)
    if not raw:
        return {"ok": False, "detail": "模考不存在"}
    d = _mock_detail(raw)
    # 错题的「草稿纸级」拆解在后台逐题生成（走模型、按题落缓存），页面照常秒回；
    # 前端拿 stepsWarming/stepsPending 提示进度，生成完刷新就能看到具体过程。
    pending, warming = warm_mock_steps(mid)
    d["mock"]["stepsPending"] = pending
    d["mock"]["stepsWarming"] = warming or pending > 0
    return d


_WARM_LOCK = threading.Lock()
_WARMING = set()


def warm_mock_steps(mid):
    """后台把这套模考所有错题的逐题拆解生成出来（每题一次模型调用，结果落缓存）。

    返回 (待生成题数, 是否正在生成)。已在生成就不重复起线程。
    """
    raw = _mock_by_id(mid)
    if not raw:
        return 0, False
    sc = _steps_cache()
    todo = [q for q in raw["_questions"]
            if q.get("correct") is False and q.get("explanation")
            and not (sc.get(str(q.get("id"))) or {}).get("steps")]
    # 计算类模块最需要「详细过程」，排在最前面生成，别让用户先看到一堆笼统的定性题
    _PRI = {"资料分析": 0, "数量关系": 1, "判断推理": 2, "言语理解与表达": 3,
            "常识判断": 4, "政治理论": 5}
    todo.sort(key=lambda q: _PRI.get(q.get("module") or "", 9))
    if not todo:
        return 0, False
    with _WARM_LOCK:
        if mid in _WARMING:
            return len(todo), True
        _WARMING.add(mid)

    def run():
        try:
            for q in todo:
                try:
                    explain_steps(mid, q.get("qid") or q.get("id"))
                except Exception:                                     # noqa: BLE001
                    pass
        finally:
            with _WARM_LOCK:
                _WARMING.discard(mid)

    threading.Thread(target=run, daemon=True, name="steps-warm-%s" % mid).start()
    return len(todo), True


def _mock_detail(raw):
    brief = _mock_brief(raw)
    note_map = state().get("notes") or {}
    qs = []
    for q in raw["_questions"]:
        item = {
            "id": q["id"], "qid": q.get("qid"), "index": q.get("index"),
            "module": q.get("module"), "stem": q.get("stem"), "material": q.get("material"),
            "options": q.get("options") or [], "answer": q.get("answer"),
            "explanation": q.get("explanation"), "knowledge": q.get("knowledge"),
            "correct": q.get("correct"), "userAnswer": q.get("userAnswer") or "",
            "note": note_map.get(q["id"], ""),
        }
        # 错题复盘卡直接用这份结构化诊断，省得前端再拼一遍解析原文
        if q.get("correct") is False and q.get("explanation"):
            a = _q_analysis(q)
            item["analysis"] = {
                "steps": a["steps"], "method": a["method"],
                "statements": a["statements"],
                "eyes": a.get("eyes") or [], "fast": a.get("fast"),
                "rightReason": a["rightReason"], "rightCalc": a.get("rightCalc"),
                "wrongReason": a["wrongReason"], "yourNote": a["yourNote"],
                "trap": a["trap"], "distractors": a["distractors"],
            }
        qs.append(item)
    brief["questions"] = qs
    brief["position"] = raw.get("position")
    brief["plan"] = mock_plan(raw)
    brief["wrongCount"] = sum(1 for q in qs if q.get("correct") is False)
    return {"ok": True, "mock": brief}


def _kp_tree_leaves(nodes, path=None):
    """展开官方知识点树，只留叶节点（带完整路径）。"""
    path = path or []
    for n in nodes or []:
        p = path + [n.get("name") or ""]
        kids = n.get("keypoints") or []
        if kids:
            for x in _kp_tree_leaves(kids, p):
                yield x
        else:
            yield [x for x in p if x], n


def _weak_from_tree(raw, limit=12):
    """用粉笔官方知识点树统计弱项：题量 <2 的不算（偶然性太大）。"""
    rows = []
    for path, n in _kp_tree_leaves(raw.get("keypointTree")):
        total = n.get("questionCount") or 0
        correct = n.get("correctCount") or 0
        wrong = total - correct
        if total < 2 or wrong <= 0:
            continue
        rows.append({
            "name": path[-1] if path else "", "path": " > ".join(path),
            "total": total, "wrong": wrong, "time": n.get("time") or 0,
            "accuracy": round(correct * 100 / total),
        })
    rows.sort(key=lambda x: (-x["wrong"], x["accuracy"], -x["time"]))
    return rows[:limit]


def _mock_prev(raw):
    """时间上紧邻的上一套模考（mock_papers 已按 createdTime 倒序）。"""
    cur = raw.get("createdTime") or 0
    for p in mock_papers():
        if p is raw:
            continue
        if (p.get("createdTime") or 0) < cur:
            return p
    return None


def _mock_compare(raw, mods):
    """与上一期的分数 / 分模块正确率对比，没有上一期时返回 None。"""
    prev = _mock_prev(raw)
    if not prev:
        return None
    pb = _mock_brief(prev)
    pmap = {m["name"]: m for m in pb["modules"]}
    rows = []
    for m in mods:
        p = pmap.get(m["name"])
        rows.append({
            "name": m["name"], "accuracy": m["accuracy"],
            "prev": p["accuracy"] if p else None,
            "delta": (m["accuracy"] - p["accuracy"]) if p else None,
        })
    score = raw.get("score") or 0
    return {
        "id": pb["id"], "name": pb["name"], "date": pb["date"],
        "score": pb["score"], "fullMark": pb["fullMark"],
        "delta_score": round(score - (pb["score"] or 0), 1),
        "delta_beat": round((pb.get("scoreRank") or 0) - (raw.get("scoreRank") or 0), 1),
        "modules": rows,
    }


def _mock_time(raw):
    """各模块用时 vs 预设时限，找超时黑洞。"""
    rows = []
    for ch in raw.get("chapters") or []:
        n = ch.get("questionCount") or 0
        preset = ch.get("presetTime") or 0
        done = ch.get("elapsedTime") or 0
        rows.append({
            "module": ch.get("name") or "", "questionCount": n,
            "preset": preset, "elapsed": done, "over": done - preset,
            "per_question": round(done / n) if n else 0,
        })
    rows.sort(key=lambda x: -x["over"])
    return rows


# 每日题量上限：数量关系性价比低（考场挑题+猜），政治理论靠碎片背诵不靠题海
MOCK_DAILY_CAP = {"数量关系": 5, "政治理论": 15, "常识判断": 15}
MOCK_DAILY_MIN = 5


def _daily_split(top, total):
    """按提分潜力分配每日题量，数量关系封顶，避免把时间喂给低性价比模块。"""
    if not top:
        return []
    caps = {m["name"]: min(total, MOCK_DAILY_CAP.get(m["name"], total)) for m in top}
    weights = {m["name"]: max(0.1, m["potential"]) * (0.5 if m["name"] == "数量关系" else 1.0)
               for m in top}
    counts = {m["name"]: min(MOCK_DAILY_MIN, caps[m["name"]]) for m in top}
    left = total - sum(counts.values())
    while left > 0:
        room = [m for m in top if counts[m["name"]] < caps[m["name"]]]
        if not room:
            break
        wsum = sum(weights[m["name"]] for m in room) or 1.0
        for m in room:
            if left <= 0:
                break
            add = max(1, int(round(left * weights[m["name"]] / wsum)))
            add = min(add, caps[m["name"]] - counts[m["name"]], left)
            counts[m["name"]] += add
            left -= add
    return [{"module": m["name"], "count": counts[m["name"]]} for m in top]


def mock_plan(raw):
    """按本次模考的分模块正确率 / 知识点错题，生成可执行的提分方案。"""
    brief = _mock_brief(raw)
    score = raw.get("score") or 0
    wrong_count = sum(1 for q in raw["_questions"] if q.get("correct") is False)
    mods = []
    for m in brief["modules"]:
        target = MOCK_TARGETS.get(m["name"], 70)
        acc = m["accuracy"]
        gain = round(max(0, (target - acc) / 100.0) * m["presetScore"], 1)
        mods.append(dict(m, target=target, gap=max(0, target - acc), potential=gain,
                         status="优势" if acc >= target else ("接近" if target - acc <= 10 else "薄弱")))
    mods.sort(key=lambda x: -x["potential"])

    kp = {}
    for q in raw["_questions"]:
        names = q.get("knowledge")
        names = names if isinstance(names, list) else [x for x in (names or "").split("、") if x]
        for k in names:
            s = kp.setdefault(k, {"name": k, "total": 0, "wrong": 0})
            s["total"] += 1
            if q.get("correct") is False:
                s["wrong"] += 1
    weak_kp = _weak_from_tree(raw)
    if not weak_kp:
        # 老数据没有官方知识点树，退回按解析里的知识点平铺统计
        weak_kp = [s for s in kp.values() if s["wrong"] > 0]
        weak_kp.sort(key=lambda x: (-x["wrong"], -round(x["wrong"] * 100 / x["total"])))
        weak_kp = [dict(s, accuracy=round((s["total"] - s["wrong"]) * 100 / s["total"]))
                   for s in weak_kp[:12]]

    top = [m for m in mods if m["potential"] > 0][:3]
    names = [m["name"] for m in top]
    total_potential = round(sum(m["potential"] for m in mods), 1)
    target_score = min(brief["fullMark"], round(score + total_potential, 1))
    base_daily = int(state()["plan"].get("daily_questions") or 20)
    daily_n = max(base_daily, 40)
    daily = {"daily_questions": daily_n, "split": _daily_split(top, daily_n)}

    phases = []
    time_rows = _mock_time(raw)
    over_mods = [t["module"] for t in time_rows if t["over"] > 0]
    if top:
        kick = "、".join(names[:2])
        weak_names = "、".join([k["name"] for k in weak_kp[:4]]) or "错题对应知识点"
        split_txt = "、".join("%s 每天 %d 题" % (s["module"], s["count"]) for s in daily["split"])
        phases.append({
            "title": "第 1 周：错题回炉",
            "focus": "把这次模考的 {} 道错题逐题弄懂，补 {} 的基础。".format(wrong_count, weak_names),
            "tasks": [
                "每天 20 道错题重做（先重做再加错题本）",
                "{}，做完必须口述错因".format(split_txt or kick),
                "常识判断/政治理论利用碎片时间背高频，不做新题海",
            ],
        })
        tasks23 = [
            "资料分析：每天 2 篇，限时 12 分钟，错题当天复盘公式",
            "判断推理：每天 15 题，图推/定义/加强削弱轮换",
            "言语理解：每天 15 题，限时 15 分钟；数量关系每天 5 题只做基础四类",
            "每周日跟一场粉笔模考，只做前半场也要计时",
        ]
        if over_mods:
            tasks23.insert(0, "本次 {} 超出限时，专项练习一律掐表，先把单模块压回限时内".format(
                "、".join(over_mods)))
        phases.append({
            "title": "第 2-3 周：专项限时",
            "focus": "主攻 {}，按考场节奏限时。".format(kick),
            "tasks": tasks23,
        })
        phases.append({
            "title": "第 4 周：全真冲刺",
            "focus": "整卷节奏与取舍，目标从 {} 分提到 {} 分。".format(score, target_score),
            "tasks": [
                "每周 2 套全真模考（严格 9:00-11:00），做完当天复盘",
                "固定答题顺序：常识→言语→判断→资料→数量，数量留最后 10 分钟",
                "只复习错题本 + 薄弱知识点，不再开新资料",
            ],
        })

    tips = [{"module": m["name"], "tip": MOCK_TIPS.get(m["name"], "")} for m in top]
    return {
        "current_score": score, "full_mark": brief["fullMark"],
        "target_score": target_score, "potential": total_potential,
        "modules": mods, "weak_knowledge": weak_kp,
        "phases": phases, "tips": tips, "daily": daily,
        "compare": _mock_compare(raw, mods), "time": time_rows,
        "summary": "本次 {} 分，按模块差距优先补 {}，预计可提升 {} 分。".format(
            score, "、".join(names) or "错题", total_potential),
    }


# ---------------------------------------------------------------- 模块下钻：错题诊断
# 「错题的相同点」只从卷面真实字段算：知识点标签、题号、题干/材料字数、正确答案、模块用时。
# 推不出来的（比如这份报告没回传 userAnswer）就明确说没有，不硬凑。
MATERIAL_KP = {"文字资料", "统计表", "统计图", "综合资料", "柱状图", "折线图",
               "饼图", "条形图", "图形资料"}


def _q_kps(q):
    """题目的知识点标签：mock_papers 里已被拼成「、」串，导入前的原始数据是 list。"""
    k = q.get("knowledge")
    if isinstance(k, list):
        return [x for x in k if x]
    return [x for x in str(k or "").split("、") if x]


def _q_len(q):
    return len(q.get("material") or "") + len(q.get("stem") or "")


# 解析里判错/判对的口径词，用来从原文里捞出某个选项的定性
BAD_WORDS = ("错误", "不正确", "不符", "排除", "不能", "并非", "偷换", "无中生有",
             "无关", "不当", "无法", "不构成", "不满足")
_OPT_RE = re.compile(r"([A-F])\s*项")
_SENT_RE = re.compile(r"(?<=[。！])")
_BLANK_RE = re.compile(r"(第[一二三四五]空|第[1-5]空)")
_NEG_RE = re.compile(r"选非|错误的|不正确|不属于|不能推出|不符合|有误|除外")


def _clean_exp(exp):
    """解析原文去掉公式图片与【文段出处】，只留能读的文字。"""
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", exp or "")
    t = re.sub(r"【[^】]*】[^\n]*", "", t)
    # 图片抽掉后留下的空括号 / 空槽（化学式、纯图片数据）不要留在正文里冒充填空题
    t = re.sub(r"[（(]\s*[）)]", "", t)
    t = re.sub(r"[，、]\s*(?=[，、。；])", "", t)
    return re.sub(r"\s+", " ", t).strip()


_IMG_MD_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")


def _formula_tex(q):
    """按题干关键词推一个 LaTeX 公式，替代解析里丢失的公式图片。"""
    stem = _plain(q.get("stem") or "")
    opts = " ".join(_plain(o.get("text") or "") for o in q.get("options") or [])
    if "百分点" in opts and re.search(r"比重|占比|占", stem):
        return r"\text{比重差}=\frac{\text{部分量}}{\text{整体量}}\times\frac{a-b}{1+a}"
    if re.search(r"平均", stem) and re.search(r"%|增长", opts):
        return r"\text{平均数增长率}=\frac{a-b}{1+b}"
    if re.search(r"增长量|增量", stem):
        return r"\text{增长量}=\frac{\text{现期量}\times r}{1+r}"
    if re.search(r"基期", stem):
        return r"\text{基期量}=\frac{\text{现期量}}{1+r}"
    if re.search(r"比重|占比|所占|占", stem):
        return r"\text{比重}=\frac{\text{部分量}}{\text{整体量}}"
    if re.search(r"平均|人均|单产|每亩", stem):
        return r"\text{平均数}=\frac{\text{总量}}{\text{份数}}"
    if re.search(r"倍", stem):
        return r"\text{倍数}=\frac{A}{B}"
    if re.search(r"增长率|增速", stem):
        return r"\text{增长率}=\frac{\text{现期量}-\text{基期量}}{\text{基期量}}"
    # 题干看不出来时，再看解析开头自报的题型
    exp = _plain(q.get("explanation") or "")[:200]
    if "混合增长率" in exp:
        return r"r_1<r<r_2\text{（居中但不正中）}"
    if "基期" in exp:
        return r"\text{基期量}=\frac{\text{现期量}}{1+r}"
    if "增长量" in exp or "增量" in exp:
        return r"\text{增长量}=\frac{\text{现期量}\times r}{1+r}"
    return ""


def _ratio_tex(prefix, tab):
    """逐项公式：能从统计表缓存里对上行名就写真实数字，对不上返回空。"""
    if tab:
        tail = _plain(prefix)[-30:]
        for row in tab.get("rows") or []:
            if not row or row[0] == "合计" or row[0] not in tail:
                continue
            try:
                part, whole = float(row[1]), float(row[2])
            except (TypeError, ValueError, IndexError):
                break
            if whole > 0:
                return r"\frac{%d}{%d}\approx %.1f\%%" % (part, whole, part / whole * 100)
            break
    return ""


def _rich_exp(q):
    """把解析里的公式图片换成 $LaTeX$：否则正文只剩「根据公式：，则」。"""
    raw = q.get("explanation") or ""
    if not _IMG_MD_RE.search(raw):
        return raw
    parts = _IMG_MD_RE.split(raw)
    base = _formula_tex(q)
    tab = _table_of(q)
    if not base and not tab:
        return raw  # 不是资料分析、也认不出公式：维持原来的做法，直接去图
    out = parts[0]
    calc = None
    got = 0
    for i, seg in enumerate(parts[1:], 1):
        tex = base if i == 1 else _ratio_tex(out, tab)
        if not tex and i > 1 and got < 2:
            if calc is None:
                calc = _calc_for(q) or {}
            tex = calc.get("tex") if got == 0 else calc.get("tex2")
            if tex:
                got += 1
        if tex:
            out += "$%s$" % tex
        elif i > 1 and got == 0 and (parts[i - 1] or "").strip():
            # 复原不了的算式用省略号占位，别留一段空白让人以为漏字
            out += r"$\cdots$"
        out += seg
    # 「根据公式：比重 $比重=…$」读起来重复，把公式前那个词去掉
    out = re.sub(r"(根据公式[：:])\s*[^\s$，。；]{1,8}\s*(?=\$\\text\{)", r"\1", out)
    # 公式被替换后，「，解得 ，」这种空挂的连接词要清掉
    out = re.sub(r"[，,]?\s*(?:解得|可得|得)\s*(?=[，。；、])", "", out)
    out = re.sub(r"[，,]\s*[，,]", "，", out)
    return re.sub(r"\s+([，。；、])", r"\1", out)


def _sentences(exp):
    return [s.strip() for s in _SENT_RE.split(_clean_exp(exp)) if s.strip()]


def _trim(text, n=110):
    t = re.sub(r"\s+", " ", text or "").strip("，。；; ")
    return t if len(t) <= n else t[:n] + "…"


def _trim_tex(text, n=140):
    """带 $…$ 的文本截断时对齐公式边界，别把 LaTeX 拦腰砍断。"""
    t = re.sub(r"\s+", " ", text or "").strip("，。；; ")
    if len(t) <= n:
        return t
    cut = t[:n]
    if cut.count("$") % 2:
        cut = cut[:cut.rfind("$")]
    return cut.rstrip("，,；; ") + "…"


def _verdict(text):
    t = text or ""
    if re.search(r"当选|符合文意|符合语境|保留", t):
        return "right"
    # 「正确」只认紧跟选项名的那种（「A项正确，…」），避免法条正文里的「符合」「正确」误判
    if re.match(r"^\s*[”\"']*[A-F]?\s*项?\s*正确", t):
        return "right"
    if any(w in t for w in BAD_WORDS):
        return "wrong"
    return ""


def _clauses(sent):
    return [c.strip() for c in re.split(r"[，,；;]", sent) if c.strip()]


def _option_clause(sent, letter):
    """从一句话里摘出「X 项…」那一段；多项共用一个结论时（「均无法…，排除」）把结论补上。"""
    cls = _clauses(sent)
    start = None
    for i, c in enumerate(cls):
        if re.search(r"%s\s*项" % re.escape(letter), c):
            start = i
            break
    if start is None:
        return ""
    parts = [cls[start]]
    j = start + 1
    while j < len(cls) and not _OPT_RE.search(cls[j]):
        parts.append(cls[j])
        if any(w in cls[j] for w in ("排除", "当选", "符合文意", "符合语境", "保留")):
            break
        j += 1
    if j < len(cls) and _OPT_RE.search(cls[j]):
        # 后面接了别的选项 → 往后找它们共用的那句结论
        for k in range(j, len(cls)):
            if _OPT_RE.search(cls[k]):
                continue
            if _verdict(cls[k]):
                parts.append(cls[k])
                break
    text = "，".join(parts)
    # 只摘到「排除A项」这种半截话时，退回整句，至少能看出推理
    if len(text) < 16:
        text = sent
    return _trim_tex(text, 320 if "$" in text else 140)


def _option_notes(q):
    """逐项说明：能捞到解析原文就摘，捞不到就空着，不编。"""
    sents = _sentences(_rich_exp(q))
    ans = (q.get("answer") or "").strip().upper()
    out = {}
    for opt in q.get("options") or []:
        key = (opt.get("key") or "").strip().upper()
        if not key:
            continue
        best = ""
        for s in sents:
            if not re.search(r"%s\s*项" % re.escape(key), s):
                continue
            c = _option_clause(s, key)
            if not c:
                continue
            v = _verdict(c)
            if key == ans:
                best = c          # 正确项：选非题里解析也会写「X项错误」，照样保留
            elif v == "wrong":
                best = c
                break
            elif not best:
                best = c
        if best:
            out[key] = best
    return out


# ---------------------------------------------------------------- 组合选择题
# 选项是「①② / ①③」这类陈述组合，官方解析会逐条写「①正确，…③错误，…」。
# 这类题真正该讲的是：每条陈述判对错 → 选项里含错项就整项作废 → 剩下的就是答案。
# 直接照抄整段解析没用，所以这里重新算一遍排除过程。
_CIRCLED_CHARS = "①②③④⑤⑥⑦⑧"
_COMBO_MARK_RE = re.compile(r"(?=[①②③④⑤⑥⑦⑧](?:正确|错误))")
_COMBO_SHARED = ("正确表述为", "而非", "应为", "应改为")


def _combo_opt(text):
    """选项文本是「①②」这类升序组合（2-4 条）时返回规范串，否则空。"""
    t = (text or "").strip()
    if not 2 <= len(t) <= 4:
        return ""
    if any(ch not in _CIRCLED_CHARS for ch in t):
        return ""
    idx = [_CIRCLED_CHARS.index(ch) for ch in t]
    if idx != sorted(idx) or len(set(idx)) != len(idx):
        return ""
    return t


def _is_combo(q):
    """组合选择题。

    语句排序（①②③④ 的排列）、语句填空（①处）、细节判断（①③④⑤）选项也长这样，
    但它们问的是句子位置，不能套「逐条判对错」，所以先按模块和解析写法排除。
    """
    if "言语" in (q.get("module") or ""):
        return False
    opts = [_combo_opt(o.get("text")) for o in (q.get("options") or [])]
    if sum(1 for x in opts if x) < 3:
        return False
    exp = _clean_exp(q.get("explanation"))
    if not exp:
        return False
    marks = set(re.findall(r"(?:^|[。；，\s])([①②③④⑤⑥⑦⑧])\s*(?:正确|错误)", exp))
    return len(marks) >= 3


def _combo_short(text, n=95):
    """逐条判定下的一句话理由：先取第一句，太长再按逗号截断。"""
    t = re.sub(r"^[，,。；;：:\s]+", "", text or "")
    t = re.sub(r"\s+", " ", t).strip("，。；; ")
    if not t:
        return ""
    for sep in ("。", "；"):
        head = t.split(sep)[0]
        if 8 <= len(head) <= n:
            t = head
            break
    if len(t) > n:
        cut = t[:n]
        pos = max(cut.rfind("，"), cut.rfind(","))
        t = (cut[:pos] if pos >= 35 else cut) + "…"
    return t


def _combo_label(text, verdict):
    if verdict == "正确":
        return "与题干相符"
    rules = (
        (("颠倒", "反作用于"), "关系说反了"),
        (("而非", "正确表述为", "应为"), "应为正确表述"),
        (("偷换",), "偷换概念"),
        (("未体现", "未涉及"), "题干未体现"),
        (("绝对", "唯一", "完全"), "绝对化"),
        (("无关", "无中生有"), "无中生有"),
    )
    for pats, label in rules:
        if any(p in (text or "") for p in pats):
            return label
    return "表述有误"


def _combo_statements(q):
    """把解析拆成「① 正确 / ③ 错误」逐条判定。"""
    exp = _clean_exp(q.get("explanation"))
    out = {}
    for seg in _COMBO_MARK_RE.split(exp):
        m = re.match(r"^([①②③④⑤⑥⑦⑧])(正确|错误)[，,：:、]?\s*(.*)$", seg.strip(), re.S)
        if not m:
            continue
        no, verdict, body = m.group(1), m.group(2), m.group(3)
        if no in out:
            continue
        out[no] = {
            "no": no,
            "verdict": "正确" if verdict == "正确" else "错误",
            "reason": _combo_short(body),
            "label": "",
        }
    for no in [c for c in _CIRCLED_CHARS if c in out]:
        st = out[no]
        st["label"] = _combo_label(st["reason"], st["verdict"])
    # 「①错误，②正确，正确表述为…」这种共用一句理由的，把后一句补给前面空着的那条
    ordered = [out[c] for c in _CIRCLED_CHARS if c in out]
    for i, st in enumerate(ordered):
        if st["reason"] or i + 1 >= len(ordered):
            continue
        nxt = ordered[i + 1]
        if nxt["verdict"] == "正确" and any(w in nxt["reason"] for w in _COMBO_SHARED):
            st["reason"] = nxt["reason"]
    return ordered


def _q_combo_pack(q):
    """组合选择题的诊断：逐条判定 + 排除过程，不是摘抄解析。"""
    ans = (q.get("answer") or "").strip().upper()
    ua = (q.get("userAnswer") or "").strip().upper()
    options = []
    for o in q.get("options") or []:
        key = (o.get("key") or "").strip().upper()
        combo = _combo_opt(o.get("text"))
        if key and combo:
            options.append({"key": key, "text": combo})
    combo_of = {o["key"]: o["text"] for o in options}
    statements = _combo_statements(q)
    by_no = {s["no"]: s for s in statements}
    wrong_nos = [s["no"] for s in statements if s["verdict"] == "错误"]
    used = set("".join(combo_of.values()))
    unknown = [c for c in _CIRCLED_CHARS if c in used and c not in by_no]

    def bad_in(key):
        return [ch for ch in combo_of.get(key, "") if ch in wrong_nos]

    # 正常组合题：排除含错项的选项；选非题（答案是含错项的那一项）：反过来挑含错项
    neg = bool(_NEG_RE.search(q.get("stem") or ""))
    pick_wrong = neg or bool(bad_in(ans))

    split_txt = "、".join("%s＝%s" % (o["key"], o["text"]) for o in options)
    judge_txt = "、".join("%s%s" % (s["no"], s["verdict"]) for s in statements)
    if not judge_txt:
        judge_txt = "解析没有逐条定性，只能按考点回读题干"
    if pick_wrong:
        hit = ["%s（含%s）" % (o["key"], "、".join(bad_in(o["key"])))
               for o in options if bad_in(o["key"])]
        step3 = "本题要选「表述错误」的项：含错误表述的是 %s，所以选 %s。" % (
            "、".join(hit) or "无", ans)
        title = "组合选择题 · 先逐条判对错，再挑错项"
        tip = "选非题不要顺手选「看起来对」的选项，先给每条陈述打对错，含错项的那一个才是答案。"
    else:
        drop = ["%s（含%s）" % (o["key"], "、".join(bad_in(o["key"])))
                for o in options if o["key"] != ans and bad_in(o["key"])]
        step3 = "排除含错误表述的选项：%s → 只剩 %s。" % (
            "；".join(drop) or "其余选项都含错项", ans)
        title = "组合选择题 · 先逐条判对错，再排除"
        tip = "组合选项不用逐字比原文：先把陈述判对错，含错项的选项整项作废，比硬背答案稳。"

    method = {
        "title": title,
        "concrete": True,
        "steps": [
            "拆选项：" + split_txt + "。先看清每个字母对应哪几条陈述。",
            "逐条判对错：" + judge_txt + "（依据见下面的逐条判定）。",
            step3,
            "复核：%s＝%s，%s；组合里只要有一条被否定，整项都不能选。" % (
                ans, combo_of.get(ans, ""),
                "、".join("%s判为%s" % (s["no"], s["verdict"]) for s in statements
                         if s["no"] in combo_of.get(ans, "")) or "解析未逐条展开"),
        ],
    }

    # ---- 你选的项错在哪：指到具体是哪一条陈述把整项否掉 ----
    wrong_reason = ""
    if ua and ua in combo_of:
        bad = bad_in(ua)
        if bad:
            detail = []
            for no in bad:
                st = by_no.get(no) or {}
                detail.append("%s%s：%s" % (no, st.get("verdict", "错误"),
                                           st.get("reason") or "解析未展开"))
            holders = [o["key"] for o in options if set(bad) & set(o["text"])]
            if pick_wrong:
                wrong_reason = ("你选 %s＝%s。本题要选表述错误的那一项，%s 正是被否定的表述，"
                                "所以 %s 就是答案方向；但正确答案是 %s＝%s。" % (
                                    ua, combo_of[ua], "；".join(detail), ua,
                                    ans, combo_of.get(ans, "")))
            else:
                wrong_reason = ("你选 %s＝%s，问题出在 %s。组合选项是「一票否决」："
                                "只要含一个被否定的表述，整项就不能选。含 %s 的选项有 %s，"
                                "已经全被排除，所以 %s 不能选。" % (
                                    ua, combo_of[ua], "；".join(detail), "、".join(bad),
                                    "、".join(holders), ua))
        else:
            wrong_reason = ("你选 %s＝%s，这几条陈述本身没有被判错，但本题要的是「%s」"
                            "所对应的那组表述；对照下面的逐条判定看它差在哪一条，"
                            "正确项是 %s＝%s。" % (
                                ua, combo_of[ua], _trim(q.get("stem") or "", 30),
                                ans, combo_of.get(ans, "")))

    # ---- 正确答案依据：只讲答案组合里的那几条为什么成立 ----
    ans_nos = list(combo_of.get(ans, ""))
    if pick_wrong:
        right_reason = "%s＝%s：%s。本题问的是表述错误的一项，含错项的组合才符合题意。" % (
            ans, combo_of.get(ans, ""),
            "；".join("%s%s%s" % (no, by_no.get(no, {}).get("verdict", ""),
                                 ("：" + by_no[no]["reason"]) if by_no.get(no, {}).get("reason") else "")
                     for no in ans_nos) or "解析未逐条展开")
    else:
        right_reason = "%s＝%s：%s。这几条都判为正确，且其余选项都含错项，所以选 %s。" % (
            ans, combo_of.get(ans, ""),
            "；".join("%s%s%s" % (no, by_no.get(no, {}).get("verdict", "正确"),
                                 ("：" + by_no[no]["reason"]) if by_no.get(no, {}).get("reason") else "")
                     for no in ans_nos) or "见逐条判定",
            ans)

    # ---- 其他选项：写清各自被哪条陈述拖累 ----
    distractors = []
    for o in options:
        if o["key"] == ans:
            continue
        bad = bad_in(o["key"])
        if bad:
            notes = []
            for no in bad:
                st = by_no.get(no) or {}
                notes.append("%s%s%s" % (no, st.get("verdict", "错误"),
                                        ("：" + st["reason"]) if st.get("reason") else ""))
            note = "含 " + "、".join(bad) + " → " + "；".join(notes)
        elif unknown:
            note = "含 %s，解析没有明确判定；按题干回读后再排除。" % "、".join(
                [c for c in o["text"] if c in unknown])
        else:
            note = "各条都没被判错，但不在正确组合里；对照上面的逐条判定排除。"
        distractors.append({"key": o["key"], "text": o["text"], "note": _trim(note, 160)})

    trap = {
        "name": "组合选择题没逐条判对错",
        "kind": "type",
        "fix": "先把 ①②③④ 逐条标「正确 / 错误」，再按组合排除：选项里只要含一个错项就整项作废；"
               "选非题则反过来，挑含错项的那一项。别整段读解析，只盯每条陈述的定性词。",
        "evidence": ("你选 %s＝%s，%s 就是被否定的那一条。" % (ua, combo_of[ua], "、".join(bad_in(ua))))
                    if (ua in combo_of and bad_in(ua)) else "",
    }

    return {
        "answer": ans, "userAnswer": ua,
        "yourText": combo_of.get(ua, ""), "rightText": combo_of.get(ans, ""),
        "steps": [], "method": method, "statements": statements,
        "rightReason": _trim(right_reason, 240),
        "wrongReason": _trim(wrong_reason, 260),
        "yourNote": _trim(wrong_reason, 200),
        "trap": trap, "distractors": distractors,
    }


# ---------------------------------------------------------------- 这道题怎么做
def _method(q):
    """按题型给可执行的解法步骤，和「解析原文摘录」分开。

    通用规则：审题 → 找依据 → 排除 → 验证；不同模块换成对应动作。
    """
    mod = q.get("module") or ""
    tags = _q_kps(q)
    joined = " ".join(tags)
    stem = q.get("stem") or ""
    neg = bool(_NEG_RE.search(stem))

    def pack(title, steps):
        return {"title": title, "steps": steps}

    if "言语" in mod:
        if any(k in joined for k in ("排序", "确定顺序", "确定捆绑", "首句", "尾句")):
            return pack("语句排序 · 定首句—抓捆绑—验顺序", [
                "先看选项的首句分布：下定义、背景引入、提出话题的句子更适合做首句，含指代词/关联词后半截的不能开头。",
                "再抓捆绑：指代词找上文、关联词找配对、时间词排先后，把必须相邻的句子绑在一起。",
                "用捆绑代入选项排除，最后通读一遍验证话题和逻辑是否连贯。",
            ])
        if any(k in joined for k in ("填空", "实词", "成语", "逻辑填空")):
            return pack("逻辑填空 · 找呼应点—辨词义—代回验证", [
                "先不看选项，按横线数量标出几个空，判断每空考实词还是成语。",
                "回横线前后找依据：搭配对象、解释说明、并列/转折的呼应词，先把「必须填什么」定下来。",
                "辨选项：近义词拆成「侧重 A / 侧重 B」，再对感情色彩和程度轻重。",
                "把选定的词代回原句读一遍，搭配别扭或语义重复的直接排除。",
            ])
        if "细节" in joined:
            return pack("细节判断 · 拆选项—回原文—逐字比对", [
                "先把选项拆成「主体 + 时间 + 范围 + 条件」四要素。",
                "带着要素回原文定位，逐字比对，重点防偷换概念、时态、范围和绝对化。",
                "原文没提到的比较、原因、影响，一律按无中生有排除。",
            ])
        return pack("片段阅读 · 找主旨句—定重点—对选项", [
            "先看提问方式，分清是主旨、意图、标题还是细节。",
            "回原文找主旨句（首尾句、转折/因果之后），标出文段主体和作者态度。",
            "选项只留「主体对 + 重点对」的，偷换主体、扩大范围、只覆盖局部的都排除。",
        ])
    if "数量" in mod:
        return pack("数量关系 · 设未知数—列等量—解—代回", [
            "先判断题型（工程/行程/利润/排列组合/容斥），把题目里的等量关系写成一句话。",
            "设未知数（尽量设问的量），按等量关系列方程，注意单位统一。",
            "解出后代回原题验证，检查是否符合「整数、正数、不超过总量」这些隐含条件。",
        ])
    if "资料" in mod:
        return pack("资料分析 · 定位—列式—估算—核对", [
            "先看问题问的是现期/基期、同比/环比、比重/平均数，圈出时间和指标。",
            "回材料定位对应数据，把公式写在草稿上再代数，别凭印象。",
            "选项差距大就截位估算，差距小再精算；最后核对单位、量级和「多/少」的方向。",
        ])
    if "判断" in mod:
        if any(k in joined for k in ("图形", "六面体", "空间", "截面")):
            return pack("图形推理 · 先看元素—再找规律—代入验证", [
                "先看元素组成：相同看位置（平移/旋转/翻转），相似看叠加，不同先数数量（面→线→点）。",
                "把数出来的规律排成序列，确认是等差、周期还是对称。",
                "拿规律逐项代入选项，只保留唯一符合的。",
            ])
        if "定义" in joined:
            return pack("定义判断 · 拆要件—逐项对照", [
                "把定义拆成「主体 + 方式 + 目的 + 结果」几个要件。",
                "逐项对照，缺一个要件就排除；注意问的是「属于」还是「不属于」。",
            ])
        if any(k in joined for k in ("削弱", "加强", "前提", "论点", "论据")):
            return pack("论证题 · 找结论—看论据—判选项", [
                "先找结论句（因此/可见/说明之后），再找支撑它的论据。",
                "削弱找「断开联系/举反例/另有他因」，加强找「补论据/搭桥」，前提找「没它不行」。",
                "选项必须直接作用在论证链条上，无关项和削弱过头的不选。",
            ])
        if "类比" in joined:
            return pack("类比推理 · 先定关系—再比选项", [
                "先用一句话说出两个词的关系（种属、组成、功能、对应、因果）。",
                "关系定死后逐项比对，注意先后顺序和词性要一致。",
            ])
        return pack("判断推理 · 先定题型—再套规则", [
            "先看提问方式确定题型（图形/定义/类比/逻辑），不同题型的规则不能混用。",
            "按题型规则提取关键信息，再逐项排除。",
        ])
    if any(k in mod for k in ("常识", "政治", "法律")) or any(
            k in joined for k in ("政治理论", "法律", "常识", "历史", "地理", "科技")):
        steps = []
        if neg:
            steps.append("审题：本题问的是「错误 / 不属于」的那一项，判对之后要反向选。")
        steps += [
            "先把四个选项逐个判对错，不要一上来就凭眼熟选。",
            "每个选项写出「主体 + 关键表述」，与记忆中的规范表述对比，重点防偷换主体、绝对化和时间错位。",
            "判完后按题目要求选：选是题挑表述正确的，选非题挑被否定的那一个。",
        ]
        return pack("常识/政治 · 逐项判对错" + ("（选非）" if neg else ""), steps)
    return pack("通用解法 · 审题—定位—排除—验证", [
        "先读提问，圈出问的是「正确/错误」「属于/不属于」，避免答反。",
        "带着问题回题干或材料定位关键句，把依据写成一句话。",
        "逐项比对排除，最后把答案代回题干验证一遍。",
    ])


def _steps(q):
    """把解析拆成「先看什么 → 再判什么」的步骤，供前端按条渲染。"""
    exp = _clean_exp(_rich_exp(q))
    if not exp:
        return []
    marks = list(_BLANK_RE.finditer(exp))
    if marks:
        steps = []
        for i, m in enumerate(marks[:4]):
            seg = exp[m.start(): marks[i + 1].start() if i + 1 < len(marks) else len(exp)]
            sents = _sentences(seg)
            clue = ""
            for s in sents:
                if "根据" in s or "可知" in s:
                    clue = s
                    break
            if not clue and sents:
                clue = sents[0]
            clue = re.sub(r"^第[一二三四五1-5]空[，,]\s*", "", clue)
            steps.append({"title": m.group(1), "text": _trim(clue, 180)})
        return steps
    if "方法一" in exp:
        ms = list(re.finditer(r"方法[一二三]", exp))
        steps = []
        for i, m in enumerate(ms[:3]):
            seg = exp[m.start(): ms[i + 1].start() if i + 1 < len(ms) else len(exp)]
            sents = _sentences(seg)
            text = sents[0] if sents else seg
            if re.search(r"为\s+元", text):
                text = re.sub(r"为\s+元", "为（公式见图）元", text)
            elif re.search(r"(为|解得|可得|即)\s*$", text):
                text += "（公式见图，点复盘看原解析）"
            steps.append({"title": m.group(0), "text": _trim(text, 180)})
        return steps
    sents_all = _sentences(exp)
    # 常识/法律类解析是「A项正确…D项错误…」逐项对照：思路就是逐项判对错，不硬拆引文
    if sum(1 for s in sents_all if re.match(r"^[\s”\"']*[A-F]项(正确|错误)", s)) >= 2:
        for s in sents_all:
            if s.startswith("本题考查"):
                return [{"title": "考点", "text": _trim(s, 80)}]
        return []
    # ①②③ 只有出现在句首时才是步骤：展开图里的「公共边①和②」、语句排序里的「①句」都不是
    is_sort = any(any(k in t for k in ("排序", "确定顺序", "确定捆绑", "确定首句", "首句特征"))
                  for t in _q_kps(q))
    marks2 = [] if is_sort else list(re.finditer(r"(?:^|[。；\n])\s*([①-⑨])", exp))
    if len(marks2) >= 2:
        steps = []
        for i, m in enumerate(marks2[:4]):
            pos = m.start(1)
            end = marks2[i + 1].start(1) if i + 1 < len(marks2) else len(exp)
            steps.append({"title": exp[pos], "text": _trim(exp[pos + 1:end], 180)})
        return steps
    steps = []
    for s in sents_all:
        if s.startswith(("故正确答案", "故本题", "因此正确答案", "本题为选非题")):
            break
        if len(s) < 12 or _OPT_RE.match(s):
            continue
        if len(set(_OPT_RE.findall(s))) >= 2 and not is_sort:
            continue
        steps.append({"title": "", "text": _trim_tex(s, 420 if "$" in s else 200)})
        if len(steps) >= 3:
            break
    if not steps:
        sents = _sentences(exp)
        if sents and sents[0].startswith("本题考查"):
            steps = [{"title": "考点", "text": _trim(sents[0], 80)}]
    return steps


# 易错点规则：先看「你选的那项为什么错」的原话，再看知识点标签，最后才退到首个标签。
# 命中第一条就返回，所以具体的（搭配/呼应）要排在笼统的（常识/理论）前面。
_TRAP_RULES = [
    (("搭配",), "搭配不当",
     "看到成语先别比意思：圈出横线前后的动词/名词，检查对象、范围、固定搭配能不能接上，再用「X项…与…搭配不当」自检。"),
    (("呼应", "对应"), "漏看呼应点",
     "回文段找与横线同义或反义的那一句（解析里的「根据…可知」），用原词回指验证；比喻、意象类尤其容易漏。"),
    (("侧重", "词义", "语义"), "近义词侧重没分清",
     "把近义词拆成「侧重 A / 侧重 B」两行，再对文段强调的那一点，别因为「都说得通」就放过。"),
    (("感情色彩", "褒贬"), "感情色彩不符",
     "先定文段的褒贬（看修饰语），把选项按褒/中/贬分组，不同色的直接排除。"),
    (("程度", "轻重"), "程度轻重失调",
     "找文段里的程度提示（更、极、稍、完全），选项的轻重对不上就排除。"),
    (("偷换", "替换"), "偷换概念/时态",
     "细节题把选项拆成「主体 / 时间 / 范围 / 条件」回原文逐字核对，换掉一个词就是错项。"),
    (("无中生有", "未提及", "无关"), "被无中生有项带走",
     "选项里出现原文没提的比较、原因、影响，先标可疑，再回原文找依据，找不到就不选。"),
    (("绝对", "唯一", "完全"), "绝对化表述",
     "看到「都 / 一定 / 唯一 / 完全」先警惕，回原文确认有没有这种绝对口径。"),
    (("范围", "扩大", "缩小"), "范围被偷换",
     "注意「部分 / 全部」「某省 / 全国」「同比 / 环比」这类范围词。"),
    (("并列", "递进", "转折", "因果"), "逻辑关系没对齐",
     "先标关联词（并列 / 递进 / 转折 / 因果），选与逻辑方向一致的词。"),
    (("确定顺序", "语句排序", "排序"), "语句排序没抓捆绑",
     "先看首句（下定义 / 背景引入），再用指代词、关联词做捆绑，最后验证时间或逻辑顺序。"),
    (("细节判断",), "细节比对漏项",
     "把选项拆成「主体 / 时间 / 范围 / 条件」回原文逐项打勾，重点防偷换、绝对化、无中生有。"),
    (("标题填入",), "标题偏题或过大",
     "标题要同时覆盖文段主体 + 主要意思；新闻类先看导语，别选只覆盖某一段的。"),
    (("语句填空",), "语句衔接不顺",
     "先看横线位置：开头总起、中间承上启下、结尾总结，再对齐主语和话题。"),
    (("接语选择",), "下文推断跳步",
     "只看尾句新出现的话题，按话题一致推下一段，不要自己补结论。"),
    (("对称",), "对称规律没数全",
     "先数对称轴条数和方向，再看轴对称面的数量，别只凭整体像不像。"),
    (("数量规律", "面数量", "黑白块", "图形"), "图形规律没数全",
     "元素不同先数面 → 线 → 点，把数量排成序列看等差/周期，再拿选项验证。"),
    (("六面体", "空间重构", "截面", "立体"), "空间关系没定锚点",
     "先定一个面/一条棱做锚点，按相邻、相对、公共点关系排除，别在脑子里整体旋转。"),
    (("增长率",), "增长率口径混淆",
     "先写公式再代数：增长率=增长量/基期；分清同比/环比、现期/基期、百分点和%。"),
    (("比重", "占比"), "比重口径混淆",
     "比重=部分/整体；两期比重先比「部分增速 vs 整体增速」判断升降。"),
    (("平均数", "平均"), "平均数公式记混",
     "平均数=总量/份数，注意单位和问的是现期还是基期。"),
    (("利润", "经济"), "等量关系列错",
     "先设进价/售价，把「利润=售价-进价」「折扣=现价/原价」写成式子再代数。"),
    (("工程", "完工"), "工程总量没设对",
     "给完工时间 → 设总量为时间的最小公倍数，效率=总量/时间。"),
    (("排列组合", "概率"), "分类分步搞混",
     "分类用加法、分步用乘法；先判断有序/无序、放回/不放回。"),
    (("简单加减", "增长量", "现期", "基期", "综合分析", "统计"), "计算/口径出错",
     "先把公式写在草稿上再代数，算完回头核对单位、时间范围和「多/少」的方向。"),
    (("行政法", "法条", "法律", "诉讼法", "行政处罚", "刑法", "民法", "宪法", "侵权", "民法典"), "法条细节记混",
     "记「主体 + 程序 + 期限」三要素；选非题先逐个判选项对错再选。"),
    (("削弱", "加强", "前提", "论点", "论据"), "论证结构没拆清",
     "先找结论，再找论据，最后看选项是补论据、断联系还是举反例。"),
    (("定义",), "定义要件没抓全",
     "把定义拆成「主体 + 方式 + 目的 + 结果」，逐项对照，缺一个要件就排除。"),
    (("政治理论", "重要会议", "重要文件"), "理论表述记混",
     "按「会议/文件 — 主题 — 关键词」做对照表，重点记易混提法的顺序。"),
    (("物理", "化学", "生物", "地理", "历史", "文化", "科技", "常识"), "常识记忆模糊",
     "把错项对应的知识点写成一句话卡片（关键词 + 易混点），当天和隔天各回看一次。"),
]


def _rule_for(text):
    for pats, name, fix in _TRAP_RULES:
        if any(p in (text or "") for p in pats):
            return name, fix
    return None, None


# ---------------------------------------------------------------- 题眼 / 速算
# 错题绝大多数死在「看漏一个词」上：把这几个词单独列出来，并在题干里高亮。


def _eyes(q):
    """从题干里抓「题眼」：命中一个词就等于少踩一个坑。"""
    stem = q.get("stem") or ""
    mat = q.get("material") or ""
    eyes, seen = [], set()

    def add(hit, label, why):
        hit = (hit or "").strip()
        if not hit or hit in seen:
            return
        seen.add(hit)
        eyes.append({"hit": hit, "label": label, "why": why})

    # ① 时间区间：材料里没有的区间必须自己倒推，资料分析最常错在这
    m = re.search(r"(\d{1,2})\s*[-—~至]\s*(\d{1,2})\s*月", stem)
    if m:
        a, b = m.group(1), m.group(2)
        # 材料常常是图片，月份信息退而求其次从解析里找
        ctx = mat + " " + (q.get("explanation") or "")
        span = re.search(r"(\d{1,2})\s*[-—~至]\s*(\d{1,2})\s*月", ctx)
        if span and int(span.group(2)) > int(b) and a == "1":
            last = span.group(2)
            add(m.group(0), "时间区间要倒推",
                "题里只有「1–%s 月」累计值和「%s 月」单月值，%s–%s 月没有直接给："
                "要用 1–%s 月的数减掉 %s 月。直接拿累计值相减，就是这题最常见的错法。" % (last, last, a, b, last, last))
        else:
            add(m.group(0), "时间区间要倒推",
                "题干问的区间材料里没有直接给，要用累计值减掉区间外的月份，"
                "不要直接拿材料里的累计数去减。")

    # ② 比较方向：多/少、高/低、增长/下降
    m = re.search(r"(多|少|高|低|增加|减少|上升|下降)\s*多少", stem)
    if m:
        expr, value = _expr_of(q)
        if expr and value:
            add(m.group(0), "谁减谁不能反",
                "要的是两者的差，解析算式是 %s＝%d；减号左右两边各是一个量，先各自算出来再相减。"
                "顺序写反会得到 −%d，而四个选项全是正数，所以只能按这个方向相减。"
                % (expr, int(round(value)), int(round(value))))
        else:
            add(m.group(0), "比较方向",
                "问的是两者的差：先确定谁减谁，再核对正负号和单位，"
                "「多/少」答反是这题最常见的错法。")
    m = re.search(r"(多|少|高|低)\s*(?:了)?\s*[\d.]+\s*(?:万|亿|%|％|个|人|次|元)", stem)
    if m:
        add(m.group(0), "问的是差额不是总量",
            "先算出两个量再相减，别把其中一个数当成答案。")

    # ③ 同比 / 环比
    for word, why in (
        ("同比", "同比是和去年同期比，材料里给的「同比增长」也是同一口径，别拿相邻月份当基期。"),
        ("环比", "环比是和上一个统计周期比，跨年时尤其容易和同比搞混（例如 1 月环比是去年 12 月）。"),
    ):
        if word in stem:
            add(word, "口径：%s" % word, why)

    # ④ 比重 / 占比 / 平均
    if re.search(r"比重|占比|比例", stem):
        add("比重", "部分 ÷ 整体", "比重 = 部分值 ÷ 整体值；问两期比重变化，先比「部分增速 vs 整体增速」。")
    m = re.search(r"(平均|人均|单位面积|亩产|单价)", stem)
    if m:
        add(m.group(0), "平均数 = 总量 ÷ 份数",
            "先把总量和份数对齐（时间、地区都一致），再相除；问「平均每月」记得除月数。")

    # ⑤ 增长量 / 增长率 / 倍数
    if "增长量" in stem or re.search(r"(增加|增长|减少|下降)了?\s*多少", stem):
        add("增长量", "不是增长率",
            "增长量 = 现期 − 基期；如果只给了增长率，先求基期再减，别直接乘增长率。")
    if "增长率" in stem or "增速" in stem:
        add("增长率", "分母是基期",
            "增长率 = 增长量 ÷ 基期值；材料给的是现期值时，基期 = 现期 ÷ (1 + 增长率)。")
    if re.search(r"多少倍|是.{0,10}的\s*几倍", stem):
        hit = "多少倍" if "多少倍" in stem else "几倍"
        add(hit, "倍数 vs 多几倍",
            "「A 是 B 的几倍」= A ÷ B；「A 比 B 多几倍」= A ÷ B − 1，两个问法差 1。")

    # ⑥ 选非题
    m = re.search(r"(不正确|不属于|不符合|不能|除外|有误|错误的是)", stem)
    if m:
        add(m.group(0), "选非题",
            "题目要的是被否定的那一项：先把四个选项逐个判对错，再选「错」的那个，"
            "表述正确的选项再顺眼也不能选。")

    # ⑦ 数量关系：极值 / 整除 / 组合
    m = re.search(r"(最多|最少|至多|至少|最大|最小)", stem)
    if m:
        add(m.group(0), "极值问法",
            "先定约束再求极值：问「至少」多用反向构造，问「最多」先满足限制条件再往大凑。")

    # ⑧ 判断题的问法
    m = re.search(r"(最能削弱|最能加强|前提|假设|不能支持|不能削弱|解释)", stem)
    if m:
        label = "论证题问法"
        add(m.group(0), label,
            "先看问法再选方向：削弱找断联系/举反例/另有他因，加强找补论据/搭桥，"
            "前提找「没它不行」，问「不能」的要反向挑。")

    # ⑨ 言语题：横线数量与问法
    if "依次填入" in stem:
        n = len(re.findall(r"[\u00a0\u3000 ]{2,}", stem))
        add("依次填入", "先后顺序不能换",
            ("题干有 %d 个空，选项的顺序必须和空一一对应；先把每个空单独定死，再排除顺序不符的项。" % n)
            if n else "选项顺序必须和横线一一对应，别把第二个空的词填到第一个空。")

    # 题干里的数字年份只留一个提示：材料与题干年份不一致时
    y_stem = set(re.findall(r"(20\d{2})\s*年", stem))
    y_mat = set(re.findall(r"(20\d{2})\s*年", mat))
    if y_stem and y_mat and not (y_stem & y_mat):
        add(sorted(y_stem)[0] + "年", "题干年份和材料不一致",
            "题干问的年份在材料里没有独立表，需要用表里的相邻年份或累计值换算。")

    # 每条题眼补一句本题的具体数值，别只给空泛规则
    for e in eyes:
        extra = _eye_value(e["hit"], q)
        if extra and extra not in e["why"]:
            e["why"] = e["why"] + extra

    return eyes[:4]


def _eye_value(hit, q):
    """题眼在本题里对应的实际数值：能直接引用就不让他再翻材料。"""
    txt = _plain(q.get("material") or "") + " " + _plain(q.get("explanation") or "")
    if "同比" in hit or "环比" in hit:
        word = "环比" if "环比" in hit else "同比"
        m = re.search(word + r"[^，。；\d]{0,6}(\d+(?:\.\d+)?%)", txt)
        if m:
            return "本题材料给的是%s %s，基期 = 现期 ÷（1＋%s）。" % (word, m.group(1), m.group(1))
        other = "同比" if word == "环比" else "环比"
        if re.search(other, txt):
            return "材料里只给了%s，别拿它当%s用。" % (other, word)
    if "占" in hit or "比重" in hit or "比例" in hit:
        m = re.search(r"占[^，。；]{0,8}?(\d+(?:\.\d+)?%)", txt)
        if m:
            return "材料里已经给出占比 %s，直接比大小，不用再除一遍。" % m.group(1)
    if "倍" in hit:
        m = re.search(r"(\d+(?:\.\d+)?)\s*倍", txt)
        if m:
            return "材料/解析里出现的是 %s 倍，问「多几倍」记得减 1。" % m.group(1)
    return ""


def _num_of(text):
    """选项里的数字：去掉千分位、百分号和单位，只留数字本体。"""
    t = (text or "").replace(",", "").replace("，", "").replace(" ", "")
    m = re.search(r"-?\d+(?:\.\d+)?", t)
    return m.group(0) if m else ""


_PURE_NUM_RE = re.compile(
    r"^\s*(?:上升|下降|增长|减少|约|超过)?\s*(-?\d+(?:\.\d+)?)\s*"
    r"(?:%|％|万|亿|元|人|个|次|件|倍|吨|米|厘米|千米|公里|平方米|立方米|公顷|亩|"
    r"小时|分钟|秒|天|日|岁|箱|台|套|张|页|本|棵|头|只|公斤|千克|克|斤|升|度|个百分点)?\s*$")


def _pure_num(text):
    """只有「纯数值/带单位的单个数值」才算可比较的数值选项，区间和排序题不算。"""
    t = _plain(text)
    if re.search(r"[-–~至]|以上|以下", t):
        return ""
    m = _PURE_NUM_RE.match(t)
    return m.group(1) if m else ""


_EXPR_RE = re.compile(r"\(?-?\d[\d,]{2,}(?:\.\d+)?\)?(?:\s*[-+×xX÷/*]\s*\(?-?\d[\d,]{2,}(?:\.\d+)?\)?){1,}")


def _norm_expr_text(t):
    """把解析里的全角括号、全角运算符统一成 ASCII，方便解析算式。"""
    return ((t or "").replace("（", "(").replace("）", ")").replace("－", "-")
            .replace("—", "-").replace("＋", "+").replace("×", "*").replace("÷", "/"))


def _eval_expr(s):
    # 只允许数字和四则运算符，避免把解析里的其他内容当代码执行
    if not re.fullmatch(r"[0-9+\-*/(). ]+", s or ""):
        return None
    s = re.sub(r"(?<![\d.])0+(?=\d)", "", s)  # 去掉 064 这类前导 0，别动小数位
    try:
        v = eval(s)  # noqa: S307 - 字符集已限制为四则运算
    except Exception:
        return None
    return v if isinstance(v, (int, float)) else None


def _expr_of(q, only_addsub=True, want_div=False):
    """从解析里揪出真实算式，比如 (233278-40964)-(168800-39734)。"""
    for text in (q.get("explanation") or "", q.get("stem") or ""):
        for m in _EXPR_RE.finditer(_norm_expr_text(text)):
            raw = m.group(0).strip().replace(",", "")
            if only_addsub and re.search(r"[*/]", raw):
                continue
            if want_div and not re.search(r"[*/]", raw):
                continue
            if len(re.findall(r"\d+", raw)) < 2:
                continue
            val = _eval_expr(raw)
            if val is None or val <= 0:
                continue
            return raw, val
    return None, None


def _expr_tail(expr, n):
    """把算式里的每个数换成它的后 n 位，运算符保持不变。"""
    return re.sub(r"\d+", lambda m: m.group(0)[-n:], expr)


_TOK_RE = re.compile(r"\d+|[-+*/()]")


def _mod_walk(expr, mod_n):
    """按 mod_n 把算式一步步算给用户看，返回 (过程行, 末位结果)。

    例如 ((78-64)-(00-34), 100) → ["78－64＝14", "0－34 不够减，借 100 看成 100－34＝66",
    "14－66 也不够减，借 100 看成 114－66＝48"], 48
    """
    toks = _TOK_RE.findall(expr or "")
    if not toks:
        return [], None
    pos, lines = 0, []

    def peek():
        return toks[pos] if pos < len(toks) else ""

    def take():
        nonlocal pos
        t = toks[pos]
        pos += 1
        return t

    def addsub():
        v = muldiv()
        while peek() in ("+", "-") and peek():
            op = take()
            r = muldiv()
            raw = v - r if op == "-" else v + r
            res = raw % mod_n
            if op == "-" and raw < 0:
                lines.append("%d－%d 不够减，借 %d 看成 %d－%d＝%d" % (v, r, mod_n, v + mod_n, r, res))
            else:
                lines.append("%d%s%d＝%d" % (v, "＋" if op == "+" else "－", r, res))
            v = res
        return v

    def muldiv():
        v = atom()
        while peek() in ("*", "/") and peek():
            op = take()
            r = atom()
            v = (v * r) % mod_n if op == "*" else (v // r if r else v)
        return v

    def atom():
        nonlocal pos
        t = take()
        if t == "(":
            v = addsub()
            if peek() == ")":
                take()
            return v
        if t == "-":
            return (-atom()) % mod_n
        return int(t) % mod_n

    try:
        val = addsub()
    except Exception:
        return [], None
    if pos != len(toks):
        return [], None
    return lines, val


_IMG_MD_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_UNIT_RE = r"(?:亿元|万元|亿人|万人|人次|平方米|平方公里|公顷|公里|千米|吨|元|人|个|次|件|台|%|％)"
_NAME_VAL_RE = re.compile(
    r"([\u4e00-\u9fa5]{2,14}?)"
    r"(完成投资|投资额|投资|收入|支出|规模|总额|金额|数量|人数|产量|销量|面积|工资|利润|产值|占比|比重|增速)?"
    r"(?:为|达到|达)?\s*(\d[\d,]*(?:\.\d+)?)\s*(" + _UNIT_RE + r")")
_CALC_RE = re.compile(
    r"\d+(?:\.\d+)?(?:\s*[-+×÷*/]\s*\(?\d+(?:\.\d+)?\)?){1,3}\s*=\s*\d+(?:\.\d+)?")


def _plain(t):
    """去掉图片 markdown，压平空白。"""
    return re.sub(r"\s+", " ", _IMG_MD_RE.sub(" ", t or "")).strip()


def _sents(t):
    return [s.strip() for s in re.split(r"[。；\n]", _plain(t)) if len(s.strip()) >= 6]


def _bigrams(s):
    s = re.sub(r"[^\u4e00-\u9fa5\d]", "", s or "")
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _clip(s, n=64):
    s = (s or "").strip()
    return s if len(s) <= n else s[:n] + "…"


def _facts(q, limit=2):
    """材料里跟题干最相关、带数字的句子 —— 相当于人工做题时的「定位」。"""
    stem = q.get("stem") or ""
    mat = _plain(q.get("material") or "")
    if not re.search(r"\d", mat):
        mat = _plain(q.get("explanation") or "")
    sg = _bigrams(stem)
    rows = []
    for i, s in enumerate(_sents(mat)):
        if not re.search(r"\d", s) or re.match(r"^(?:注|备注|\d[.、])", s):
            continue
        # 数字全在公式图片里的句子：上图抽掉图片后只剩「， 元/台」「分别为：」这种空洞，不能当定位依据
        if re.search(r"(?:分别为|分别|如下|可得)\s*[：:]?\s*$", s):
            continue
        if re.search(r"[，、：]\s+(?:[^，。；]{0,3}(?:元|台|件|亿元|%))", s):
            continue
        nums = len(re.findall(r"\d+(?:\.\d+)?", s))
        rows.append((len(sg & _bigrams(s)) * 3 + min(nums, 4), -i, s))
    if not rows:
        return []
    rows.sort(reverse=True)
    out, used = [], set()
    for _, _, s in rows:
        if s in used:
            continue
        used.add(s)
        out.append(_clip(s, 70))
        if len(out) >= limit:
            break
    return out


def _named_values(q, limit=5):
    """材料里的「名称 + 数字 + 单位」，用来把抽象方法落到本题的具体数据上。"""
    mat = _plain(q.get("material") or "") or _plain(q.get("explanation") or "")
    vals, seen = [], set()
    for m in _NAME_VAL_RE.finditer(mat):
        name = re.sub(r"^(?:其中|从|而|和|及|与|年|月|，|、)+", "", m.group(1))
        name = name.strip("，、 ")
        if len(name) < 3 or re.search(r"\d|同比|环比|增长|增速|下降|上升|去年|上年|超过|不到|高于|低于|分别", name):
            continue
        num, unit = m.group(3).replace(",", ""), m.group(4)
        if (name, num) in seen:
            continue
        seen.add((name, num))
        vals.append((name, num, unit))
        if len(vals) >= limit:
            break
    return vals


def _calc_ok(expr):
    """只留真正算得对的式子：解析里被截断的「1111×12=1100」这种一律丢掉。"""
    e = expr.replace("×", "*").replace("÷", "/").replace("−", "-").replace("—", "-")
    if e.count("=") != 1:
        return False
    a, b = [x.strip() for x in e.split("=")]
    if not re.fullmatch(r"[0-9+\-*/(). ]+", a) or not re.fullmatch(r"[0-9.]+", b):
        return False
    try:
        va = eval(compile(a, "<calc>", "eval"), {"__builtins__": {}}, {})       # noqa: S307
        vb = float(b)
    except Exception:                                          # noqa: BLE001
        return False
    return abs(va - vb) <= max(abs(vb) * 0.02, 0.6)


def _exp_calcs(q, limit=4):
    """解析正文里写死的中间算式，比如 4.68-4.30=0.38。"""
    out, seen = [], set()
    for m in _CALC_RE.finditer(_norm_expr_text(q.get("explanation") or "")):
        s = re.sub(r"\s+", "", m.group(0))
        # 正则从数字开始，括号可能被切掉，这里补一下让算式看起来完整
        while s.count(")") > s.count("("):
            s = "(" + s
        while s.count("(") > s.count(")"):
            s = s + ")"
        if s in seen or not _calc_ok(s):
            continue
        seen.add(s)
        out.append(s)
        if len(out) >= limit:
            break
    return out


def _exp_lines(q, pat, limit=2, n=62):
    """解析里符合某个特征的句子（列出方程、代入选项那种）。"""
    out = []
    for s in _sents(q.get("explanation") or ""):
        if len(s) >= 8 and re.search(pat, s):
            out.append(_clip(s, n))
        if len(out) >= limit:
            break
    return out


def _avg_len(raw):
    return (sum(len(_plain(t)) for _, t in raw) / len(raw)) if raw else 0


def _opt_line(raw, n=16):
    parts = []
    for k, t in raw:
        t = _plain(t) or "（选项为图片）"
        parts.append("%s %s" % (k, t if len(t) <= n else t[:n] + "…"))
    return "、".join(parts)


def _diff_desc(ints):
    """四个数字选项从哪一位开始能区分开，返回 (部位名, 位数)。"""
    if len(ints) != 4 or not all(re.fullmatch(r"\d{2,}", v) for v in ints):
        return "", 0
    for k, cn in ((1, "个位"), (2, "末两位"), (3, "末三位")):
        if len({v[-k:] for v in ints}) == 4:
            return cn, k
    return "", 0


def _fmt(v):
    if v is None:
        return ""
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return ("%.2f" % v).rstrip("0").rstrip(".")


def _match_opt(val, opts, tol=0.005):
    """算式结果落在哪个选项上（选项可能是百分数，两种量级都试一次）；取最接近的那个。"""
    if val is None or not opts:
        return ""
    best, best_gap = "", None
    for k, v in opts:
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if not f:
            continue
        for cand in (val, val * 100):
            gap = abs(f - cand)
            if gap <= max(abs(cand) * tol, 0.02) and (best_gap is None or gap < best_gap):
                best, best_gap = k, gap
    return best


def _opt_range(text):
    """区间选项 → (lo, hi)：不到45% / 超过85% / 45%~65%之间。非区间返回 None。"""
    t = _plain(text or "").replace(" ", "")
    if not re.search(r"不到|超过|以上|以下|之间|[-–~至]", t):
        return None
    nums = re.findall(r"-?\d+(?:\.\d+)?", t)
    if len(nums) != 1:
        if len(nums) == 2:
            try:
                lo, hi = float(nums[0]), float(nums[1])
                if lo <= hi:
                    return (lo, hi)
            except (TypeError, ValueError):
                return None
        return None
    v = float(nums[0])
    if re.search(r"不到|以下", t):
        return (None, v)
    if re.search(r"超过|以上", t):
        return (v, None)
    return None


def _range_key(val, ranges):
    """数值落进哪个区间选项，返回选项字母；落不进任何区间返回空。"""
    if val is None:
        return ""
    for k, r in ranges:
        lo, hi = r
        if (lo is None or val >= lo) and (hi is None or val <= hi):
            return k
    return ""


def _kind_of(stem, kps):
    t = (stem or "") + " " + (kps or "")
    if re.search(r"排序|从大到小|从小到大|最准确|最能准确|饼状图|折线图|正确的是", t):
        return "compare"
    if re.search(r"倍", t):
        return "divide"
    if re.search(r"比重|占比|比例|平均|人均|倍数|增长率|增速|上升|下降|同比|环比", t):
        return "divide"
    if re.search(r"多多少|少多少|相差|之差|差额|之和|合计|总计|总共|累计|多了|少了", stem or ""):
        return "addsub"
    if re.search(r"增长|增加|减少", t):
        return "divide"
    return "solve"


def _method_line(kps, stem=""):
    """按知识点给出这道题到底要不要除、除什么。"""
    t = (kps or "") + " " + (stem or "")
    table = (
        (r"混合增长率", "混合增长率：先「居中」——整体增速夹在两部分增速中间，用它排除区间外的选项；再「线段法」精算，距离与量成反比（用现期量代替基期量）。"),
        (r"平均数的增长率", "平均数的增长率 = (1+总量增速)÷(1+份数增速)−1，实战直接用 (a−b)÷(1+b)，只算首位就能定选项。"),
        (r"间隔增长率", "间隔增长率 r = r₁ + r₂ + r₁×r₂，两个 r 都在 10% 上下时，r₁×r₂ 只有 1% 量级，可以直接估掉。"),
        (r"间隔增长", "间隔增长量：先算两年总增速 r₁+r₂+r₁r₂，再乘基期，百化分比硬乘快。"),
        (r"两期比重|基期比重", "两期比重看「部分增速 vs 整体增速」：部分快则比重上升，慢则下降；要具体数值就 部分÷整体 再比。"),
        (r"比重|占比", "比重 = 部分 ÷ 整体，分子分母都取前三位直除，商的第一位对上哪个选项就选哪个。"),
        (r"平均数|人均", "平均数 = 总量 ÷ 份数（份数按题目定：人数、台数、月份数…），先看单位：亿元÷万台要先乘 10⁴ 换成元/台，再截三位直除。"),
        (r"倍数", "倍数 = A ÷ B；问「多几倍」再减 1，两个问法差 1。"),
        (r"基期", "基期 = 现期 ÷ (1+增长率)，分母先加后截，别先截再加。"),
        (r"增长量", "增长量 = 现期 − 基期；只给增长率时用百化分：r≈1/n，增长量 = 现期 ÷ (n+1)。"),
        (r"增长率|增速", "增长率 = 增长量 ÷ 基期 = 增长量 ÷ (现期 − 增长量)，材料给「同比增长 X 亿元」就是这个式子。"),
        (r"和差倍比", "和差倍比：先按比例设未知数（设成整数份），再用和/差列一个方程，别设两个未知数。"),
        (r"工程|完工", "工程问题：赋值总量为时间的最小公倍数，效率就是整数，全程只算整数。"),
        (r"相遇|追及|行程", "行程问题：同向是速度差、反向是速度和；环形跑道每相遇一次合跑一圈。"),
        (r"利润|经济", "经济利润：先统一按「成本 = 100」赋值，折扣、利润率全部变成整十整百的数。"),
        (r"排列组合|概率", "排列组合先分类再相乘；概率题优先反面算（1 − 对立事件）。"),
        (r"最值|至少|至多", "最值问题：问「至少」反向构造（让其他项尽量大），问「最多」先满足约束再往大凑。"),
    )
    for pat, line in table:
        if re.search(pat, t):
            return line
    return ""


# ---------------------------------------------------------------- 具体怎么算
# 粉笔解析里的公式几乎全是 latex 图片，正文只剩「可列式：　，解得　」这种空壳。
# 下面几个求解器改成直接从解析正文里抠数字，按题型把本题的数代进去算一遍；
# 只有算出来的结果能对上某个选项才输出，避免瞎算。
_RATE_ITEM_RE = re.compile(
    r"([\u4e00-\u9fa5]{2,18}?)(?:为|达到|达|是)?\s*(\d[\d,]*(?:\.\d+)?)\s*"
    r"(万亿元|万亿|万人次|万人|人次|万台|万个|万件|万吨|万元|亿元|万手|百万手|平方米|公顷|公里|千米|"
    r"台|个|件|吨|手|人|元|亩)?\s*(?:[（(][^）)]{1,8}[）)])?\s*[，,、]?\s*"
    r"同比(?:增速|增长率|增幅)?\s*(增长|下降|减少|回落|上升|为|是)?\s*(\d+(?:\.\d+)?)\s*%")
_TOTAL_RE = re.compile(
    r"(?:全国|合计|总计|总量|全部)[\u4e00-\u9fa5]{0,10}?(?:为|是|达到|达|共)?\s*"
    r"(\d[\d,]*(?:\.\d+)?)\s*"
    r"(万人次|万人|人次|万台|万个|万件|万吨|万元|亿元|台|个|件|吨|人|元)")


def _fnum(v, nd=0):
    try:
        return ("{:,.%df}" % nd).format(v) if nd else "{:,.0f}".format(v)
    except (ValueError, TypeError):
        return str(v)


def _nice(v, nd=1):
    s = ("%.*f" % (nd, v)).rstrip("0").rstrip(".")
    return s or "0"


def _period_of(text):
    """从一句话里挑出时段：优先区间（1-6月），其次单月，再季度，最后年份。"""
    t = text or ""
    for pat in (r"\d{1,2}\s*[-—~至]\s*\d{1,2}\s*月", r"\d{4}\s*年[一二三四]季度", r"\d{1,2}\s*月", r"\d{4}\s*年"):
        m = re.search(pat, t)
        if m:
            return re.sub(r"\s+", "", m.group(0))
    return ""


def _rate_items(q):
    """解析正文里的「名称 + 现期量 + 单位 + 同比增速」，这是唯一还能读出来的数。"""
    txt = _plain(q.get("explanation") or "") + " " + _plain(q.get("material") or "")
    out, seen = [], set()
    for m in _RATE_ITEM_RE.finditer(txt):
        name = m.group(1)
        # 「2025年6月北京市…」里的月和「全年」都是时段修饰，剥掉不影响识别
        name = re.sub(r"^(?:年|月|和|及|与|其中|累计|全年|分)+", "", name).strip("，、。：: ")
        if len(name) < 2 or re.search(r"同比|环比|增长|增速|下降|上升|分别|去年|上年", name):
            continue
        try:
            val = float(m.group(2).replace(",", ""))
            rate = float(m.group(5))
        except (TypeError, ValueError):
            continue
        if val <= 0:
            continue
        if m.group(4) in ("下降", "减少", "回落"):
            rate = -rate
        unit = m.group(3) or ""
        if (name, val) in seen:
            continue
        seen.add((name, val))
        # 匹配是从数字前的中文开始截的，月份在它前面，所以往前多看十几个字再把时段补上
        ctx = txt[max(0, m.start() - 14): m.end()]
        label = "".join(x for x in (_period_of(ctx), name) if x)
        out.append({"name": name, "val": val, "unit": unit, "rate": rate,
                    "label": label, "raw": _clip(m.group(0), 46)})
    return out


def _name_pos(stem, name):
    """名称在题干里的位置；题干把「北京市接待」这类前缀省掉时用后缀兜底。"""
    p = (stem or "").find(name)
    if p >= 0:
        return p
    for k in range(len(name) - 1, 3, -1):
        p = (stem or "").find(name[-k:])
        if p >= 0:
            return p + (len(name) - k)
    return -1


def _stem_items(q, items):
    """只留题干真的提到的那几项，按出现先后排。"""
    stem = q.get("stem") or ""
    picks = []
    for it in items:
        p = _name_pos(stem, it["name"])
        if p >= 0:
            picks.append((p, it))
    picks.sort(key=lambda x: x[0])
    return [it for _, it in picks]


def _lead(v, k=3):
    s = str(int(round(abs(v))))
    return int(s[:k]) if len(s) >= k else abs(v)


def _solve_mixed(q, opts, raw, raw_map):
    """混合增长率：累计 = 两段混合，已知一段就倒推另一段（第 119 题那种）。"""
    stem = q.get("stem") or ""
    ranges = [(k, _opt_range(t)) for k, t in raw]
    ranges = [(k, r) for k, r in ranges if r]
    if not opts and not ranges:
        return None
    if not re.search(r"增长|增速", stem):
        return None
    if re.search(r"倍|增长量|增量", stem):
        return None
    if sum(1 for _, t in raw if "%" in t or "％" in t) < 2:
        return None
    items = _stem_items(q, _rate_items(q))
    best = None
    for i, one in enumerate(items):
        for two in items[i + 1:]:
            lo, hi = (one, two) if one["val"] < two["val"] else (two, one)
            v2 = hi["val"] - lo["val"]
            if v2 <= 0 or (lo["unit"] or "") != (hi["unit"] or ""):
                continue
            if len(_bigrams(lo["name"]) & _bigrams(hi["name"])) < 4:
                continue
            if abs(hi["rate"] - lo["rate"]) < 1:
                continue
            g_hi = hi["val"] * hi["rate"] / (100 + hi["rate"])
            g_lo = lo["val"] * lo["rate"] / (100 + lo["rate"])
            g2 = g_hi - g_lo
            base2 = v2 - g2
            if base2 <= 0:
                continue
            exact = 100 * g2 / base2
            key = _match_opt(exact, opts, 0.01) or _range_key(exact, ranges)
            if key:
                best = (lo, hi, v2, g_hi, g_lo, g2, base2, exact, key, "exact")
                break
            est = hi["rate"] + (hi["rate"] - lo["rate"]) * lo["val"] / v2
            key = _match_opt(est, opts, 0.02) or _range_key(est, ranges)
            if key:
                best = (lo, hi, v2, g_hi, g_lo, g2, base2, exact, key, "est")
        if best:
            break
    if not best:
        return None
    lo, hi, v2, g_hi, g_lo, g2, base2, exact, key, how = best
    unit = hi["unit"] or lo["unit"] or ""
    period = _period_of(stem) or "另一段"
    diff = hi["rate"] - lo["rate"]
    adj = abs(diff) * lo["val"] / v2
    est = hi["rate"] + diff * lo["val"] / v2
    op = "＋" if diff >= 0 else "－"
    steps = [
        "先把题干给的数摆出来：%s 是 %s %s、同比 %s%%；%s 累计 %s %s、同比 %s%%。累计增速是两段混出来的，所以 %s 的增速只能倒推。" % (
            lo["label"], _amt(lo["val"]), unit, _nice(lo["rate"]),
            hi["label"], _amt(hi["val"]), unit, _nice(hi["rate"]), period),
        "第一步，拆出 %s 的量（减法心算）：%s %s。" % (
            period, _sub_tip(hi["val"], lo["val"]), unit),
        "第二步，画一条线：%s %s%% 在一端，%s 在另一端，累计 %s%% 夹在中间。"
        "线段法只记一句 —— 距离与量成反比：量大的那段，离混合值近；量小的，离得远。" % (
            lo["label"], _nice(lo["rate"]), period, _nice(hi["rate"])),
        "第三步，两段增速差 = %s%% − %s%% = %s 个百分点。距离与量成反比：挪动量 = 增速差 × %s 的量 ÷ %s 的量 = %s × %s ÷ %s。"
        "%s" % (
            _nice(hi["rate"]), _nice(lo["rate"]), _nice(abs(diff)),
            lo["label"], period, _nice(abs(diff)), _amt(lo["val"]), _amt(v2),
            ("草稿上先把 %s : %s 化成 %d : %d 再乘除，好算得多。" % (
                _amt(lo["val"]), _amt(v2), *_simple_ratio(lo["val"], v2))
             if _simple_ratio(lo["val"], v2) else "")),
        "第四步，累计 %s%% 往 %s 那侧挪 %s 个百分点：%s%% %s %s%% = %s%%。" % (
            _nice(hi["rate"]), period, _nice(adj), _nice(hi["rate"]), op, _nice(adj), _nice(est)),
        "第五步，用增长量精确核对（增长量 = 现期 × r ÷ (1＋r)）：%s 增长量 = %s × %s%% ÷ %s%% ≈ %s；"
        "%s 增长量 = %s × %s%% ÷ %s%% ≈ %s；两段相减 ≈ %s。" % (
            hi["label"], _amt(hi["val"]), _nice(hi["rate"]), _nice(100 + hi["rate"]), _amt(g_hi),
            lo["label"], _amt(lo["val"]), _nice(lo["rate"]), _nice(100 + lo["rate"]), _amt(g_lo), _amt(g2)),
        "%s 的基期 = %s − %s = %s，增速 = %s ÷ %s ≈ %s%%，和估算的 %s%% 一致，对上 %s 项（%s），选 %s。" % (
            period, _amt(v2), _amt(g2), _amt(base2), _amt(g2), _amt(base2), _nice(exact, 1),
            _nice(est), key, _clip(raw_map.get(key, ""), 12), key),
    ]
    brief = "先减出另一段：%s − %s = %s %s；线段法 %s%% %s %s%%（= %s×%s÷%s），精确核对得 %s%% → %s 项。" % (
        _amt(hi["val"]), _amt(lo["val"]), _amt(v2), unit,
        _nice(hi["rate"]), op, _nice(adj), _nice(abs(diff)), _amt(lo["val"]), _amt(v2),
        _nice(exact, 1), key)
    near = int(round(lo["val"] / 10000.0)) * 10000
    sc = [
        "%s  %s  %s%%" % (_pad_end(lo["label"], 6), _amt(lo["val"]), _nice(lo["rate"])),
        "%s  %s  %s%%   ← 混合值" % (_pad_end(hi["label"], 6), _amt(hi["val"]), _nice(hi["rate"])),
        "",
    ] + _col_sub(hi["val"], lo["val"]) + (
        [{"t": "（=%s − %s + %s，凑整好减）" % (
            _amt(hi["val"]), _amt(near), _amt(near - lo["val"])), "k": "dim"}, ""]
        if lo["val"] >= 10000 and near > 0 else []) + (
        ["%s : %s ≈ %d : %d" % (_amt(lo["val"]), _amt(v2), *_simple_ratio(lo["val"], v2)),
         "%s × %d ÷ %d ≈ %s   ← %s 量大，离混合值近" % (
             _nice(abs(diff)), *_simple_ratio(lo["val"], v2), _nice(adj), period)]
        if _simple_ratio(lo["val"], v2) else
        ["%s × %s ÷ %s ≈ %s   ← %s 量大，离混合值近" % (
            _nice(abs(diff)), _amt(lo["val"]), _amt(v2), _nice(adj), period)]) + [
        "%s − %s = %s" % (_nice(hi["rate"]), _nice(lo["rate"]), _nice(abs(diff))),
        "",
        {"t": "%s%% %s %s%% = %s%%   →  选 %s" % (
            _nice(hi["rate"]), op, _nice(adj), _nice(est), key), "k": "ans"},
    ]
    ratio = _simple_ratio(lo["val"], v2)
    return {"title": "混合增长率 · 线段法 + 增长量核对", "steps": steps, "brief": brief,
            "viz": _scratch(sc),
            "tex": r"%s\times\frac{%d}{%d}\approx %s\text{个百分点}" % (
                _nice(abs(diff)), *(ratio or (round(lo["val"]), round(v2) or 1)), _nice(adj)),
            "tex2": r"%s\%%+%s\%%=%s\%%" % (
                _nice(hi["rate"]), _nice(adj), _nice(est))}


def _solve_ratio(q, opts, raw, raw_map):
    """倍数题：增长量倍数要先把两段增长量各算出来，再相除。"""
    stem = q.get("stem") or ""
    if "倍" not in stem or not opts:
        return None
    items = _stem_items(q, _rate_items(q))
    if len(items) < 2:
        return None
    a, b = items[0], items[1]
    if a["val"] <= 0 or b["val"] <= 0:
        return None
    unit = a["unit"] or b["unit"] or ""
    inc = bool(re.search(r"增量|增长量|增加量", stem))
    if inc:
        if a["rate"] <= -100 or b["rate"] <= -100:
            return None
        ga = a["val"] * a["rate"] / (100 + a["rate"])
        gb = b["val"] * b["rate"] / (100 + b["rate"])
        if gb == 0:
            return None
        val = ga / gb
    else:
        ga = gb = 0
        val = a["val"] / b["val"]
    key = _match_opt(val, opts, 0.02)
    if not key:
        return None
    if inc:
        steps = [
            "题干问的是「%s 的增长量 ÷ %s 的增长量」，不能直接拿现期量相除。" % (a["label"], b["label"]),
            "%s 增长量 = %s × %s%% ÷ %s%% ≈ %s %s。" % (
                a["label"], _fnum(a["val"]), _nice(a["rate"]), _nice(100 + a["rate"]), _fnum(ga), unit),
            "%s 增长量 = %s × %s%% ÷ %s%% ≈ %s %s。" % (
                b["label"], _fnum(b["val"]), _nice(b["rate"]), _nice(100 + b["rate"]), _fnum(gb), unit),
            "两者相除：%s ÷ %s ≈ %s，四个选项里只有 %s 项（%s）对得上。" % (
                _fnum(ga), _fnum(gb), _nice(val, 1), key, _clip(raw_map.get(key, ""), 12)),
        ]
        title = "增长量倍数 · 先各算增长量再除"
        brief = "两段增长量：%s×%s%%÷%s%% ≈ %s，%s×%s%%÷%s%% ≈ %s；%s ÷ %s ≈ %s → %s 项。" % (
            _fnum(a["val"]), _nice(a["rate"]), _nice(100 + a["rate"]), _fnum(ga),
            _fnum(b["val"]), _nice(b["rate"]), _nice(100 + b["rate"]), _fnum(gb),
            _fnum(ga), _fnum(gb), _nice(val, 1), key)
    else:
        extra = ("问的是「多几倍」，算出倍数后还要减 1。" if re.search(r"多几倍|多了", stem)
                 else "问的是「是……倍」，不用减 1。")
        steps = [
            "现期倍数直接除：%s ÷ %s。" % (a["label"], b["label"]),
            "%s ÷ %s ≈ %s，对上 %s 项（%s）。" % (
                _fnum(a["val"]), _fnum(b["val"]), _nice(val, 2), key, _clip(raw_map.get(key, ""), 12)),
            extra,
        ]
        title = "现期倍数 · 直接除"
        brief = "%s ÷ %s ≈ %s → %s 项。" % (_fnum(a["val"]), _fnum(b["val"]), _nice(val, 2), key)
    return {"title": title, "steps": steps, "brief": brief}


def _solve_share(q, opts, raw, raw_map):
    """现期比重：部分之和 ÷ 整体，整体从材料里抓总数。"""
    stem = q.get("stem") or ""
    if not opts or not re.search(r"占|比重|占比", stem):
        return None
    mat = _plain(q.get("material") or "") + " " + _plain(q.get("explanation") or "")
    m = _TOTAL_RE.search(mat)
    if not m:
        return None
    total = float(m.group(1).replace(",", ""))
    unit = m.group(2)
    if total <= 0:
        return None
    exp = _plain(q.get("explanation") or "")
    vals, seen = [], set()
    for mm in re.finditer(r"(\d[\d,]*(?:\.\d+)?)\s*" + re.escape(unit), exp):
        v = float(mm.group(1).replace(",", ""))
        if v <= 0 or v >= total or v in seen:
            continue
        seen.add(v)
        vals.append(v)
    if len(vals) < 2:
        return None
    vals.sort(reverse=True)
    top = re.search(r"前\s*([1-9])\s*(?:名|个|位|省|家)", stem)
    n = min(int(top.group(1)), len(vals)) if top else len(vals)
    parts = vals[:n]
    s = sum(parts)
    pct = s / total * 100
    key = _match_opt(pct, opts, 0.01)
    if not key:
        return None
    gap = total - s
    one = total / 100.0
    steps = [
        "整体：%s，直接取 %s %s，把它当成 100%%，这样后面就不用做除法。" % (
            _clip(m.group(0), 30), _fnum(total), unit),
        "部分：题干要前 %d 名，把解析里的数一个个加，加一个报一次结果：%s %s。" % (
            n, _sum_chain(parts), unit),
        "加法结果 %s，离整体 %s 只差 %s，所以不用算 %s ÷ %s，只算这个零头。" % (
            _fnum(s), _fnum(total), _fnum(gap), _fnum(s), _fnum(total)),
        "零头 %s 占整体几个 1%%：整体的 1%% 是 %s，%s ÷ %s ≈ %s 个 1%%，就是 %s%%。" % (
            _fnum(gap), _fnum(one), _fnum(gap), _fnum(one), _nice(gap / one, 1), _nice(gap / total * 100, 1)),
        "100%% － %s%% = %s%%，对上 %s 项（%s），选 %s。" % (
            _nice(gap / total * 100, 1), _nice(pct, 1), key, _clip(raw_map.get(key, ""), 12), key),
    ]
    add = "+".join(str(int(v)) for v in parts[:2])
    if len(parts) > 2:
        add += r"+\cdots+" + str(int(parts[-1]))
    sc = _col_add(parts) + [""] + _col_sub(total, s) + [
        "",
        "%s 的 1%% = %s" % (_fnum(total), _fnum(one)),
        "%s ÷ %s ≈ %s  →  %s%%" % (_fnum(gap), _fnum(one), _nice(gap / one, 1), _nice(gap / total * 100, 1)),
        {"t": "100%% − %s%% = %s%%  →  选 %s" % (
            _nice(gap / total * 100, 1), _nice(pct, 1), key), "k": "ans"},
    ]
    return {"title": "现期比重 · 部分之和 ÷ 整体", "steps": steps,
            "tex": r"\frac{%s}{%d}\approx %s\%%" % (add, int(total), _nice(pct, 1)),
            "viz": _scratch(sc),
            "brief": "%s ÷ %s ≈ %s%% → %s 项。" % (_fnum(s), _fnum(total), _nice(pct, 1), key)}


def _solve_direct(q, opts, raw, raw_map):
    """解析正文里写死的完整算式正好等于某个选项：按它复算一遍 + 末位法收口。"""
    if not opts:
        return None
    add_expr, add_val = _expr_of(q, True)
    div_expr, div_val = _expr_of(q, False, True)
    for expr, val in ((add_expr, add_val), (div_expr, div_val)):
        if not expr:
            continue
        key = _match_opt(val, opts, 0.005)
        if not key:
            continue
        steps = ["解析给的关键算式就是答案本身：%s = %s，直接对上 %s 项（%s）。" % (
            expr, _fnum(val), key, _clip(raw_map.get(key, ""), 14))]
        nums = re.findall(r"\d+(?:\.\d+)?", expr)
        if "." not in expr and all(re.fullmatch(r"\d{2,}", n) for n in nums):
            cn, lv = _diff_desc([v for _, v in opts])
            if not cn:
                cn, lv = "末两位", 2
            sub = _expr_tail(expr, lv)
            sub_val = _eval_expr(sub)
            if sub_val is not None:
                base = 10 ** lv
                res = str(int(round(sub_val)) % base).zfill(lv)
                walk, _ = _mod_walk(sub, base)
                steps.append("考场上不用算全：四个选项的%s分别是 %s，把算式每个数只留后%s位 → %s%s，算出 %s 就是 %s 项。" % (
                    cn, "、".join("%s %s" % (k, v[-lv:]) for k, v in opts),
                    "一" if lv == 1 else ("两" if lv == 2 else "三"), sub,
                    ("，" + "；".join(walk)) if walk else "", res, key))
        return {"title": "按解析算式复算", "steps": steps,
                "brief": "%s = %s → %s 项。" % (expr, _fnum(val), key)}
    return None


_TABLE_CACHE = None


def _tables():
    """统计表图片里读不出来的数，按图片地址缓存在 table_cache.json。"""
    global _TABLE_CACHE
    if _TABLE_CACHE is None:
        try:
            with open(os.path.join(STUDY_DIR, "table_cache.json"), encoding="utf-8") as f:
                _TABLE_CACHE = json.load(f) or {}
        except (OSError, ValueError):
            _TABLE_CACHE = {}
    return _TABLE_CACHE


def _table_of(q):
    mat = q.get("material") or ""
    for url, tab in _tables().items():
        if url and url in mat:
            return tab
    return None


_FRAC_TEXT = {1: "100%", 2: "50%", 3: "33.3%", 4: "25%", 5: "20%", 6: "16.7%",
              7: "14.3%", 8: "12.5%", 9: "11.1%", 10: "10%", 11: "9.1%", 12: "8.3%"}


def _frac_line(part, whole):
    """分数速算：先贴到最近的 1/n（百化分），再看分子比它多/少多少微调。"""
    if whole <= 0 or part <= 0:
        return ""
    ratio = part / whole * 100
    n = int(round(whole / part))
    if n <= 1:
        gap = whole - part
        adj = gap / whole * 100
        return "%s 整个当 100%%，分子比它少 %s（占分母的 %s%%），100%% － %s%% = %s%%" % (
            _fnum(whole), _fnum(gap), _nice(adj, 1), _nice(adj, 1), _nice(ratio, 1))
    if n <= 12:
        base = whole / n
        gap = part - base
        adj = abs(gap) / whole * 100
        sign = "＋" if gap >= 0 else "－"
        return "%s 的 1/%d = %s，分子比它%s %s（占分母的 %s%%），%s %s %s%% = %s%%" % (
            _fnum(whole), n, _fnum(base), "多" if gap >= 0 else "少", _fnum(abs(gap)),
            _nice(adj, 1), _FRAC_TEXT[n], sign, _nice(adj, 1), _nice(ratio, 1))
    a, b = _lead(part), _lead(whole)
    return "比例太小不好贴分数，截三位直除：%d ÷ %d ≈ %s%%" % (a, b, _nice(a / b * 100, 1))


def _split_tip(whole, n, base):
    """把「分母 ÷ n」写成人能跟着做的心算动作。"""
    if n == 2:
        return "对半分 %s = %s" % (_fnum(whole), _fnum(base))
    if n == 3:
        return "三等分 %s ÷ 3 ≈ %s" % (_fnum(whole), _fnum(base))
    if n == 4:
        return "对半两次 %s → %s → %s" % (_fnum(whole), _fnum(whole / 2), _fnum(base))
    if n == 5:
        return "÷10 再 ×2：%s → %s → %s" % (_fnum(whole), _fnum(whole / 10), _fnum(base))
    if n == 6:
        k = int(whole // 6)
        if k >= 1000:
            k = k // 1000 * 1000
        return "先估 6 × %s = %s，余 %s 再分，得 %s" % (
            _fnum(k), _fnum(k * 6), _fnum(whole - k * 6), _fnum(base))
    if n == 8:
        return "对半三次 %s → %s → %s → %s" % (
            _fnum(whole), _fnum(whole / 2), _fnum(whole / 4), _fnum(base))
    if n == 10:
        return "小数点左移一位 %s → %s" % (_fnum(whole), _fnum(base))
    return "%s ÷ %d ≈ %s" % (_fnum(whole), n, _fnum(base))


def _frac_detail(part, whole):
    """分数速算拆成三小步，假设做题人心算慢：找基准 → 算差 → 微调。"""
    if whole <= 0 or part <= 0:
        return []
    ratio = part / whole * 100
    one = whole / 100.0
    n = int(round(whole / part))
    if n <= 1:
        gap = whole - part
        adj = gap / whole * 100
        return [
            "分母 %s 直接当 100%%，不用做除法，只看分子差多少。" % _fnum(whole),
            "差 %s；分母的 1%% 是 %s，%s ÷ %s ≈ %s 个 1%%，也就是差 %s 个百分点。" % (
                _fnum(gap), _fnum(one), _fnum(gap), _fnum(one), _nice(gap / one, 1), _nice(adj, 1)),
            "100%% － %s%% = %s%%。" % (_nice(adj, 1), _nice(ratio, 1)),
        ]
    if n <= 12:
        base = whole / n
        gap = part - base
        adj = abs(gap) / whole * 100
        word = "多" if gap >= 0 else "少"
        sign = "＋" if gap >= 0 else "－"
        return [
            "分子 %s 大约是分母 %s 的 1/%d，先贴 1/%d = %s。%s。" % (
                _fnum(part), _fnum(whole), n, n, _FRAC_TEXT[n], _split_tip(whole, n, base)),
            "分子比基准 %s %s %s；分母的 1%% 是 %s，%s ÷ %s ≈ %s 个 1%%，所以%s %s 个百分点。" % (
                _fnum(base), word, _fnum(abs(gap)), _fnum(one), _fnum(abs(gap)), _fnum(one),
                _nice(abs(gap) / one, 1), "加" if gap >= 0 else "减", _nice(adj, 1)),
            "%s %s %s%% = %s%%。" % (_FRAC_TEXT[n], sign, _nice(adj, 1), _nice(ratio, 1)),
        ]
    a, b = _lead(part), _lead(whole)
    return ["比例太小贴不上分数，直接截三位：%d ÷ %d ≈ %s%%。" % (a, b, _nice(a / b * 100, 1))]


def _sum_chain(parts):
    """把连加写成「加一个报一次结果」，方便边加边对。"""
    acc, segs = 0.0, []
    for i, v in enumerate(parts):
        acc += v
        segs.append(_fnum(v) if i == 0 else "＋ %s = %s" % (_fnum(v), _fnum(acc)))
    return " ".join(segs)


def _sub_tip(a, b):
    """减法心算：把 b 凑成整千/整万，再加回多减的部分。凑出来是 0 说明数太小，直接写横式。"""
    for step in (10000, 1000, 100, 10):
        nice = int(round(b / step)) * step
        if nice <= 0 or nice == b or abs(nice - b) > step:
            continue
        over = abs(nice - b)
        if nice > b:
            return "把 %s 看成 %s：%s − %s = %s，多减了 %s，再加回来 = %s" % (
                _amt(b), _amt(nice), _amt(a), _amt(nice), _amt(a - nice), _amt(over), _amt(a - b))
        return "把 %s 看成 %s：%s − %s = %s，少减了 %s，再补减 = %s" % (
            _amt(b), _amt(nice), _amt(a), _amt(nice), _amt(a - nice), _amt(over), _amt(a - b))
    return "%s − %s = %s" % (_amt(a), _amt(b), _amt(a - b))


def _pad_end(text, width):
    """中文标签按「一个汉字占两位」往右补空格，草稿纸两列能对齐。"""
    t = str(text or "")
    w = sum(2 if ord(c) > 127 else 1 for c in t)
    return t + " " * max(0, width - w)


def _simple_ratio(a, b):
    """把 a:b 近似成简单整数比（如 19.4:28.8 → 2:3），误差大于 8% 就放弃。"""
    if not a or not b:
        return None
    r = a / b
    best, err = None, 0.08
    for q in range(1, 41):
        p = round(r * q)
        if p < 1 or p > 9:
            continue
        e = abs(p / q - r)
        if e < err:
            best, err = (p, q), e
    return best


def _scratch(lines, title="草稿纸 · 考场上就这么写"):
    """把速算过程还原成草稿纸上的几行竖式，不做图表。"""
    return {"type": "scratch", "title": title, "lines": lines}


def _amt(v):
    """量的小数位：48.2 保留一位，整数别带 .0（48.0 → 48）。"""
    s = ("%.1f" % float(v)).rstrip("0").rstrip(".")
    return s or "0"


def _short(name):
    """表名太长，草稿上只写简称。"""
    n = (name or "").replace("中国", "").replace("全国", "")
    return n or (name or "")


def _col_sub(a, b):
    """竖式减法：右对齐、退位清楚，比横式口算稳。"""
    x, y = _amt(a), _amt(b)
    w = max(len(x), len(y) + 1)
    return [" " + x.rjust(w), "-" + y.rjust(w), "-" * (w + 1),
            " " + _amt(a - b).rjust(w)]


def _col_add(parts):
    """竖式连加：加一个落一行，最后拉一条线写和。"""
    ss = [_fnum(int(round(v))) for v in parts]
    tot = _fnum(int(round(sum(parts))))
    w = max([len(x) for x in ss] + [len(tot)])
    return [" " + x.rjust(w) for x in ss] + ["-" * (w + 1), " " + tot.rjust(w)]


def _solve_table_share(q, opts, raw, raw_map):
    """材料是统计表图片但表值已缓存：把每个选项的比重真算一遍。"""
    tab = _table_of(q)
    stem = q.get("stem") or ""
    if not tab or not re.search(r"占|比重|占比", stem):
        return None
    cols = tab.get("cols") or []
    rows = [r for r in (tab.get("rows") or []) if r and len(r) >= 3]
    if len(cols) < 2 or len(rows) < 2:
        return None
    hits = []
    for key, _text in raw:
        name = _plain(_text).strip()
        row = next((r for r in rows if r[0] == name), None)
        if not row:
            return None  # 选项名对不上表格行，交给后面的列式模板
        try:
            part, whole = float(row[1]), float(row[2])
        except (TypeError, ValueError):
            return None
        if whole <= 0:
            return None
        hits.append((key, name, part, whole, part / whole * 100))
    if len(hits) < 2:
        return None
    low = min(hits, key=lambda x: x[4])
    ans = (q.get("answer") or "").strip().upper()
    if ans and low[0] != ans:
        return None  # 算出来跟答案不一致，说明表值录错了，宁可不输出
    brief = "逐个算 %s÷%s：%s，最低 %s → %s 项。" % (
        cols[0], cols[1],
        "、".join("%s %s%%" % (n, _nice(pct, 1)) for _k, n, _p, _w, pct in sorted(hits, key=lambda x: x[4])),
        low[1], low[0])
    steps = [
        "材料统计表「%s」读成数字（题干要的是「%s 占 %s」）：%s。" % (
            tab.get("title") or "统计表", cols[0], cols[1],
            "；".join("%s %s／%s" % (r[0], _fnum(r[1]), _fnum(r[2])) for r in rows if r[0] != "合计")),
        "别直接拿五位数相除，太容易算错。先给每个分母贴一个最近的 1/n：1/4 = 25%、1/5 = 20%、1/6 ≈ 16.7%。"
        "做法固定三步：① 分母 ÷ n 得到基准值；② 分子比基准多/少多少；③ 差额占分母几个 1%，就在基准上加减几个百分点。",
    ]
    for _k, name, part, whole, pct in sorted(hits, key=lambda x: x[4]):
        detail = _frac_detail(part, whole)
        if not detail:
            continue
        detail[0] = "【%s】%s" % (name, detail[0])
        steps.extend(detail)
    steps.append("四行结果排一下：%s。最低的是 %s，对上 %s 项，选 %s。" % (
        " ＜ ".join("%s %s%%" % (n, _nice(p, 1)) for _k, n, _p, _w, p in sorted(hits, key=lambda x: x[4])),
        low[1], low[0], low[0]))
    sc = []
    for _k, name, part, whole, pct in sorted(hits, key=lambda x: x[4]):
        n = max(2, int(round(whole / part)))
        base = whole / n
        gap = part - base
        one = whole / 100.0
        sc.append("%s  %s ÷ %s  → 贴 1/%d" % (_short(name), _fnum(part), _fnum(whole), n))
        sc.append("    %s ÷ %d = %s  （%s）" % (_fnum(whole), n, _fnum(base), _FRAC_TEXT[n]))
        sc.append("    %s %s ÷ %s ≈ %s  →  %s %s %s%% = %s%%" % (
            "多" if gap >= 0 else "少", _fnum(abs(gap)), _fnum(one),
            _nice(abs(gap) / one, 1), _FRAC_TEXT[n], "＋" if gap >= 0 else "－",
            _nice(abs(gap) / whole * 100, 1), _nice(pct, 1)))
        sc.append("")
    sc.append("排一下：" + " ＜ ".join(
        "%s %s%%" % (_short(n), _nice(p, 1)) for _k, n, _p, _w, p in sorted(hits, key=lambda x: x[4])))
    sc.append({"t": "最低是 %s → 选 %s" % (_short(low[1]), low[0]), "k": "ans"})
    return {"title": "现期比重 · 分数速算逐项比", "steps": steps, "brief": brief,
            "viz": _scratch(sc)}


def _two_items(q):
    """取本题要用到的两个「量 + 同比」：先按题干名称挑，挑不出来就用解析里的前两项。"""
    items = _stem_items(q, _rate_items(q))
    if len(items) >= 2:
        return items[:2]
    items = _rate_items(q)
    if len(items) >= 2:
        return items[:2]
    return []


_PP_RE = re.compile(r"(上升|提高|增加|下降|回落|减少)\s*(?:了)?\s*(不到|超过|大于|小于)?\s*"
                    r"(\d+(?:\.\d+)?)\s*个百分点?\s*(以上)?")


def _match_pp(diff, raw):
    """匹配「上升了/下降了 + 不到/以上 N 个百分点」这类文字选项。"""
    for key, text in raw:
        m = _PP_RE.search(_plain(text))
        if not m:
            continue
        up = m.group(1) in ("上升", "提高", "增加")
        if (diff > 0) != up:
            continue
        thr = float(m.group(3))
        mag = abs(diff)
        if m.group(4) == "以上" or m.group(2) in ("超过", "大于"):
            if mag >= thr:
                return key
        elif m.group(2) in ("不到", "小于"):
            if mag < thr:
                return key
        elif abs(mag - thr) <= 0.05 * max(thr, 0.1):
            return key
    return ""


def _labeled_pair(q):
    """解析里把部分/整体标成（A）（B）时，直接按标签取数，比按题干名称猜更准。"""
    exp = _plain(q.get("explanation") or "")
    got = {}
    for tag in ("A", "B"):
        for m in re.finditer(r"(\d[\d,]*(?:\.\d+)?)\s*[^。；;0-9]{0,8}?[（(]%s[）)]" % tag, exp):
            tail = exp[m.end(): m.end() + 28]
            rm = re.search(r"同比\s*(增长|下降|减少|上升)?\s*(\d+(?:\.\d+)?)\s*%", tail)
            if not rm:
                continue
            rate = float(rm.group(2))
            if rm.group(1) in ("下降", "减少"):
                rate = -rate
            um = re.match(r"\s*(万人次|万人|人次|万台|万个|万件|万吨|万元|亿元|平方米|公顷|公里|千米|"
                          r"台|个|件|吨|人|元|亩)", exp[m.end(1):])
            head = exp[max(0, exp.rfind("；", 0, m.start()) + 1): m.start()]
            head = head.strip("，。；：: ").rstrip("为达到是").strip("，。；：: ").split("，")[-1]
            got[tag] = {"name": head[-12:] or tag, "val": float(m.group(1).replace(",", "")),
                        "unit": um.group(1) if um else "", "rate": rate,
                        "label": head[-12:] or tag}
            break
    return [got["A"], got["B"]] if "A" in got and "B" in got else []


def _solve_shift(q, opts, raw, raw_map):
    """两期比重差 = 现期比重 × (a−b)/(1＋a)。"""
    stem = q.get("stem") or ""
    if not re.search(r"占|比重|占比", stem):
        return None
    if not any("百分点" in _plain(t) for _, t in raw):
        return None
    labeled = _labeled_pair(q)
    items = labeled or _two_items(q)
    if len(items) < 2:
        return None
    lo, hi = (items[0], items[1]) if labeled else sorted(items[:2], key=lambda x: x["val"])
    if hi["val"] <= 0 or lo["rate"] <= -100:
        return None
    share = lo["val"] / hi["val"] * 100
    diff = share * (lo["rate"] - hi["rate"]) / (100 + lo["rate"])
    key = _match_pp(diff, raw)
    if not key:
        return None
    word = "上升" if diff > 0 else "下降"
    steps = [
        "两期比重差，先认出部分和整体：部分 %s = %s %s、同比 %s%%（a）；整体 %s = %s %s、同比 %s%%（b）。" % (
            lo["label"], _fnum(lo["val"]), lo["unit"], _nice(lo["rate"]),
            hi["label"], _fnum(hi["val"]), hi["unit"], _nice(hi["rate"])),
        "先算现期比重，用分数速算：%s。" % _frac_line(lo["val"], hi["val"]),
        "核对：%s ÷ %s ≈ %s%%。" % (_fnum(lo["val"]), _fnum(hi["val"]), _nice(share, 2)),
        "再乘增速差：a − b = %s − %s = %s 个百分点，除以 (1＋a) = %s%%，得 %s%% × %s ÷ %s%% ≈ %s 个百分点。" % (
            _nice(lo["rate"]), _nice(hi["rate"]), _nice(lo["rate"] - hi["rate"]),
            _nice(100 + lo["rate"]), _nice(share, 2), _nice(lo["rate"] - hi["rate"]),
            _nice(100 + lo["rate"]), _nice(abs(diff), 2)),
        "所以比重%s了 %s 个百分点，对上 %s 项（%s），选 %s。" % (
            word, _nice(abs(diff), 2), key, _clip(raw_map.get(key, ""), 14), key),
    ]
    return {"title": "两期比重差 · 现期比重 × 增速差", "steps": steps,
            "tex": r"\frac{%d}{%d}\times\frac{%s\%%-%s\%%}{1+%s\%%}\approx %s\text{个百分点}" % (
                lo["val"], hi["val"], _nice(lo["rate"]), _nice(hi["rate"]),
                _nice(lo["rate"]), _nice(abs(diff), 2)),
            "brief": "现期比重 %s ÷ %s ≈ %s%%，再乘 (%s−%s)÷%s%% ≈ %s 个百分点 → 比重%s %s 个百分点 → %s 项。" % (
                _fnum(lo["val"]), _fnum(hi["val"]), _nice(share, 2),
                _nice(lo["rate"]), _nice(hi["rate"]), _nice(100 + lo["rate"]),
                _nice(abs(diff), 2), word, _nice(abs(diff), 2), key)}


def _solve_forecast(q, opts, raw, raw_map):
    """保持同比增量不变，算哪一年首次超过目标值。"""
    stem = q.get("stem") or ""
    if not re.search(r"增量", stem) or not re.search(r"首次|超过|哪一年", stem):
        return None
    m = re.search(r"超过\s*(\d+(?:\.\d+)?)\s*(万台|万|台|吨|亿元)?", stem)
    if not m:
        return None
    target = float(m.group(1)) * (10000 if (m.group(2) or "").startswith("万") else 1)
    items = _two_items(q)
    if not items:
        return None
    it = items[0]
    if it["rate"] <= -100:
        return None
    inc = it["val"] * it["rate"] / (100 + it["rate"])
    if inc <= 0 or it["val"] >= target:
        return None
    n = int(-(-(target - it["val"]) // inc))
    ym = re.search(r"(20\d{2})\s*年", (q.get("material") or "") + " " + stem)
    if not ym:
        return None
    year = int(ym.group(1)) + n
    key = ""
    for k, text in raw:
        if str(year) in _plain(text):
            key = k
            break
    if not key:
        return None
    unit = it["unit"]
    steps = [
        "先把每年的同比增量固定下来：%s × %s%% ÷ %s%% ≈ %s %s/年。" % (
            _fnum(it["val"]), _nice(it["rate"]), _nice(100 + it["rate"]), _fnum(inc), unit),
        "按每年加 %s 算：%s ＋ %s × n ≥ %s，即 n ≥ %s，取 n = %d 年。" % (
            _fnum(inc), _fnum(it["val"]), _fnum(inc), _fnum(target),
            _nice((target - it["val"]) / inc, 2), n),
        "%d 年 ＋ %d 年 = %d 年，对上 %s 项，选 %s。" % (
            int(ym.group(1)), n, year, key, key),
    ]
    return {"title": "现期计算 · 固定增量往未来推", "steps": steps,
            "brief": "%s × %s%% ÷ %s%% ≈ %s %s/年；( %s − %s ) ÷ %s = %s → n=%d → %d 年 → %s 项。" % (
                _fnum(it["val"]), _nice(it["rate"]), _nice(100 + it["rate"]), _fnum(inc), unit,
                _fnum(target), _fnum(it["val"]), _fnum(inc),
                _nice((target - it["val"]) / inc, 2), n, year, key)}


def _solve_base_diff(q, opts, raw, raw_map):
    """基期和差：两个量各自除以 (1＋r) 再相减。"""
    stem = q.get("stem") or ""
    if not opts or not re.search(r"比.*(?:多|少)", stem):
        return None
    if "基期" not in _plain(q.get("explanation") or ""):
        return None
    items = _two_items(q)
    if len(items) < 2:
        return None
    a, b = items[:2]
    if a["rate"] <= -100 or b["rate"] <= -100:
        return None
    ba = a["val"] / (1 + a["rate"] / 100)
    bb = b["val"] / (1 + b["rate"] / 100)
    diff = ba - bb
    key = _match_opt(diff, opts, 0.01) or _match_opt(diff / 10000, opts, 0.02)
    if not key:
        return None
    steps = [
        "基期量 = 现期 ÷ (1＋r)，两项分别倒推：%s 基期 = %s ÷ %s%% ≈ %s；%s 基期 = %s ÷ %s%% ≈ %s。" % (
            a["label"], _fnum(a["val"]), _nice(100 + a["rate"]), _fnum(ba),
            b["label"], _fnum(b["val"]), _nice(100 + b["rate"]), _fnum(bb)),
        "两者相减：%s − %s ≈ %s，换算成选项量级约 %s，对上 %s 项（%s）。" % (
            _fnum(ba), _fnum(bb), _fnum(diff),
            _nice(diff / 10000, 2) if abs(diff) >= 10000 else _nice(diff, 2),
            key, _clip(raw_map.get(key, ""), 14)),
        "注意是「两个基期相减」，不是现期先相减再折算，否则会差一截。",
    ]
    return {"title": "基期和差 · 分别倒推再相减", "steps": steps,
            "brief": "%s÷%s%% ≈ %s，%s÷%s%% ≈ %s，相减 ≈ %s → %s 项。" % (
                _fnum(a["val"]), _nice(100 + a["rate"]), _fnum(ba),
                _fnum(b["val"]), _nice(100 + b["rate"]), _fnum(bb),
                _nice(diff / 10000, 2) if abs(diff) >= 10000 else _nice(diff, 2), key)}


def _solve_template(q, raw, raw_map):
    """数字全在表格图片里、正文抠不出来时，至少把每个选项该列的式子写死。"""
    stem = q.get("stem") or ""
    if not raw or not re.search(r"占|比重|占比", stem):
        return None
    if any(_pure_num(t) for _, t in raw):
        return None
    if _rate_items(q) or _named_values(q, 2):
        return None
    names = [(k, _plain(t)) for k, t in raw if re.search(r"[\u4e00-\u9fa5]", _plain(t))]
    if len(names) < 2:
        return None
    exp = _plain(q.get("explanation") or "")
    cur = _period_of(exp) or "累计"
    m = re.search(r"(\d{1,2})\s*月", exp)
    single = ("%s月" % m.group(1)) if m else "本月"
    if single == cur:
        single = "本月"
    exprs = "；".join("%s %s：%s（%s）÷ %s（%s）" % (k, t, t, single, t, cur) for k, t in names)
    ans = (q.get("answer") or "").strip().upper()
    steps = [
        "材料是表格图片，正文里没有数字，所以这里不替你代数，只把该列的式子定死：每个选项各算一次「%s ÷ %s」。" % (single, cur),
        "四个商分别是 —— %s。" % exprs,
        "四个商比大小取最小的；分子明显小、分母明显大的那一个，只看分子就能先排掉两个。",
    ]
    if ans:
        steps.append("解析算下来最低的是 %s 项（%s），选 %s。" % (ans, _clip(raw_map.get(ans, ""), 12), ans))
    return {"title": "逐项列式 · 每个选项各算一次", "steps": steps,
            "brief": "每个选项各算一次「%s ÷ %s」，四个商里取最小 → %s 项。" % (single, cur, ans or "答案")}


def _calc_for(q):
    """资料分析错题的「具体怎么算」：优先代真数算，算不出再退回列式模板。"""
    if not re.search(r"资料", q.get("module") or ""):
        return None
    raw = [((o.get("key") or "").strip().upper(), o.get("text") or "")
           for o in q.get("options") or []]
    opts = [(k, _pure_num(t)) for k, t in raw if _pure_num(t)]
    raw_map = {k: _plain(t) for k, t in raw}
    return (_solve_mixed(q, opts, raw, raw_map)
            or _solve_ratio(q, opts, raw, raw_map)
            or _solve_share(q, opts, raw, raw_map)
            or _solve_table_share(q, opts, raw, raw_map)
            or _solve_shift(q, opts, raw, raw_map)
            or _solve_forecast(q, opts, raw, raw_map)
            or _solve_base_diff(q, opts, raw, raw_map)
            or _solve_direct(q, opts, raw, raw_map)
            or _solve_template(q, raw, raw_map))


def _fast(q):
    """资料/数量题的速算：每一步都落到本题的选项和材料数字上，不给空话。"""
    mod = q.get("module") or ""
    joined = " ".join(_q_kps(q))
    if not re.search(r"资料|数量", mod):
        return None

    stem = q.get("stem") or ""
    kps = " ".join(_q_kps(q))
    raw = [((o.get("key") or "").strip().upper(), o.get("text") or "")
           for o in q.get("options") or []]
    opts = [(k, _pure_num(t)) for k, t in raw if _pure_num(t)]
    ints = [v for _, v in opts]
    opt_map = dict(opts)
    facts = [] if "数量" in mod else _facts(q, 2)
    named = _named_values(q, 8)
    calcs = _exp_calcs(q)
    add_expr, add_val = _expr_of(q, True)
    div_expr, div_val = _expr_of(q, False, True)
    if add_expr:
        calcs = [c for c in calcs if add_expr.replace(" ", "") not in c]
    kind = _kind_of(stem, kps)
    is_sl = "数量" in mod
    raw_map = {k: _plain(t) for k, t in raw}
    add_hit = _match_opt(add_val, opts)
    div_hit = _match_opt(div_val, opts)
    has_dot = "." in ((add_expr or "") + (div_expr or ""))
    has_img_opt = any("![" in (t or "") for _, t in raw)
    text_opt = bool(raw) and not opts and not has_img_opt
    auto = None if is_sl else _calc_for(q)
    if auto:
        mode = "auto"
    elif is_sl:
        # 数量关系的解析算式大多只是中间步骤，只有结果正好等于某个选项才拿来对照
        mode = "tail" if (add_expr and add_hit and not has_dot) else "sub"
    elif add_expr and add_hit and not has_dot:
        mode = "tail"
    elif (add_expr or div_expr) and (add_hit or div_hit):
        mode = "exact"
    elif (div_expr or kind == "divide") and not text_opt:
        mode = "compare" if (named and has_img_opt) else "div"
    elif kind == "addsub" and len(opts) == 4:
        mode = "tail_opt"
    elif kind == "compare" or (named and has_img_opt):
        mode = "compare"
    elif text_opt:
        mode = "verify"
    else:
        mode = "div"
    outs = []
    title = ""

    def push(s):
        if s and s not in outs:
            outs.append(s)

    def named_line(sep="、"):
        return sep.join("%s %s%s" % (n, v, u) for n, v, u in named)

    # ---------- ⓪ 能直接把本题的数代进去算：速算只留最关键那一步 ----------
    if mode == "auto":
        title = auto["title"]
        push(auto.get("brief") or "")

    # ---------- ① 末位法：解析给了算式，且结果正好落在某个选项上 ----------
    elif mode == "tail":
        cn, lv = _diff_desc(ints)
        if not cn:
            cn, lv = "末两位", 2
        title = "末位法 · 只看%s" % cn
        push("四个选项是 %s，%s是 %s，互不相同 —— 所以这题只算%s就够，前面的高位全不用管。" % (
            _opt_line(raw),
            cn,
            "、".join("%s %s" % (k, v[-lv:]) for (k, v) in opts),
            cn))
        mod_n = 10 ** lv
        sub = _expr_tail(add_expr, lv)
        sub_val = _eval_expr(sub)
        walk, _ = _mod_walk(sub, mod_n)
        if sub_val is not None:
            res = str(int(round(sub_val)) % mod_n).zfill(lv)
            key = next((k for (k, v) in opts if v[-lv:] == res), "")
            tail = "，再一步步算：%s" % "；".join(walk) if walk else ""
            push("解析给的是 %s，每个数只留后%s位 → %s%s。" % (
                add_expr, "一" if lv == 1 else ("两" if lv == 2 else "三"), sub, tail))
            if key:
                push("算出来%s是 %s，四个选项里只有 %s（%s）对得上，落点就是 %s。" % (
                    cn, res, key, raw_map.get(key, ""), key))
            else:
                push("算出来%s是 %s，跟哪个选项都对不上，说明借位或抄数错了一位，回上一步重算。" % (cn, res))
        else:
            push("把解析里那几个数只留%s相减（不够减向前借 1），得到的结果对上哪个选项就选哪个。" % cn)
        if add_val:
            push("完整结果是 %s，只在核对量级（千还是万）时用，考场上不需要真算。" % _fmt(add_val))

    # ---------- ② 结果带小数：直接按解析算式对照选项 ----------
    elif mode == "exact":
        key = add_hit or div_hit
        expr = add_expr if add_hit else div_expr
        val = add_val if add_hit else div_val
        title = "按解析算式直接对照"
        push("解析的算式是 %s = %s，落在 %s 项（%s）上。" % (
            expr, _fmt(val), key, raw_map.get(key, "")))
        push("这题结果带小数，末位法不好用：小数位照抄，整数部分看高位，算到和选项同一位就能停，不用继续往下除。")
        push("四个选项只在整数部分或末一位上有差别，对上就可以收笔。")

    # ---------- ③ 除法类：截位直除 ----------
    elif mode == "div":
        firsts = [(k, v.replace(".", "")[:2]) for k, v in opts]
        if len(calcs) >= 3:
            title = "逐项算比 · 用解析给的中间结果"
            push("解析已经逐年/逐项算过：%s —— 这题不用再列新算式，直接数出满足条件的个数或挑出最大的那个。" % "；".join(calcs))
            if raw:
                push("选项是 %s。" % _opt_line(raw, 18))
            ml = _method_line(kps, stem)
            if ml:
                push(ml)
        else:
            title = "截位直除 · 首数法"
            is_range = bool(raw) and not opts and all(
                re.search(r"%|％|以上|以下|-", _plain(t)) for _, t in raw)
            if firsts:
                push("四个选项是 %s；前两位分别是 %s。" % (
                    _opt_line(raw), "、".join("%s %s" % kv for kv in firsts)))
            elif is_range:
                push("选项是区间（%s）：只要算出大概落在哪个区间就能选，不需要精确值。" % _opt_line(raw, 14))
            elif raw:
                push("选项是 %s，先把每个选项按式子折算成数值再比。" % _opt_line(raw, 18))
            if div_expr:
                nums = re.findall(r"\d+(?:\.\d+)?", div_expr)
                push("解析的算式是 %s ≈ %s。" % (div_expr, _fmt(div_val)))
                if len(nums) == 2:
                    a, b = nums[0], nums[1]
                    ra, rb = a[:3].ljust(3, "0"), b[:3].ljust(3, "0")
                    try:
                        est = float(ra) / float(rb)
                    except ZeroDivisionError:
                        est = None
                    if est:
                        push("分子 %s 截前三位 %s，分母 %s 截前三位 %s，%s÷%s ≈ %s。" % (
                            a, ra, b, rb, ra, rb, _fmt(round(est, 2))))
                if div_hit:
                    push("解析的完整结果落在 %s 项（%s）上。" % (div_hit, raw_map.get(div_hit, "")))
            ml = _method_line(kps, stem)
            if ml:
                push(ml)
            if opts and len(named) >= 2:
                pool = sorted(named, key=lambda t: float(t[1]) if re.fullmatch(r"[\d.]+", t[1]) else 0,
                              reverse=True)
                a, b = pool[0], pool[1]
                try:
                    demo = float(a[1]) / float(b[1])
                except (ValueError, ZeroDivisionError):
                    demo = 0
                # 只有算出来的值正好能对上某个选项，才拿出来给他看，避免瞎除
                hit = _match_opt(demo, opts) or _match_opt(demo * 100, opts) if demo else ""
                if hit:
                    push("拿本题的数试一次：%s %s%s ÷ %s %s%s ≈ %s，正好对上 %s 项。" % (
                        a[0], a[1], a[2], b[0], b[1], b[2], _fmt(round(demo, 2)), hit))
            if firsts:
                push("分子、分母各取前三位直接除（第四位四舍五入），商算到第%s位就能和选项分开，小数不用往下算。" % (
                    "一" if len({f for _, f in firsts}) == 4 else "二"))

    # ---------- ③b 四个选项都是长句：逐个验证 ----------
    elif mode == "verify":
        title = "逐项验证 · 四个选项分别算"
        desc = "四句长描述" if _avg_len(raw) > 16 else "四个短判断"
        push("选项是%s（%s），这类题没有统一算式：一个选项一个选项地回材料定位、算，对不上就划掉，别想一句公式套完。" % (
            desc, _opt_line(raw, 14)))
        ml = _method_line(kps, stem)
        if ml:
            push(ml)
        ans = (q.get("answer") or "").strip().upper()
        if ans:
            push("解析最终只留下 %s 项，说明其余三项都能在数据或单位上被否掉。" % ans)

    # ---------- ④ 加减类但没有算式：末位法，靠选项末位分辨 ----------
    elif mode == "tail_opt":
        cn, lv = _diff_desc(ints)
        if cn:
            title = "末位法 · 只看%s" % cn
            push("四个选项是 %s；%s分别是 %s，互不相同，所以这题只需要算%s。" % (
                _opt_line(raw), cn,
                "、".join("%s %s" % (k, v[-lv:]) for (k, v) in opts), cn))
            push("把材料里对应的两个数照抄，只留%s相减（不够减向前借 1），得到的%s对上哪个选项就选哪个，高位一律不写。" % (cn, cn))
        else:
            title = "首数法 · 只算前三位"
            push("四个选项是 %s，末三位仍有重复，尾数分不开，改成截前三位相加减、比首位和量级。" % _opt_line(raw))
            ml = _method_line(kps, stem)
            if ml:
                push(ml)

    # ---------- ⑤ 文字/图片/排序类：把每题的具体数据摆出来，再说怎么比 ----------
    elif mode == "compare":
        title = "逐项算再比 · 先定位到具体数据"
        opt_txt = _opt_line(raw, 18) if raw else ""
        # 选项是图片时（解析里只剩「（选项为图片）」），别把空壳选项抄出来误导
        if opt_txt and "公式" not in opt_txt and "选项为图片" not in opt_txt:
            push("选项是 %s —— %s" % (
                opt_txt,
                "全是文字/图，必须把每一项都算出来再排，不能只盯着一个数。" if not opts
                else "要按数值大小或区间落点判断。"))
        ml = _method_line(kps, stem)
        if ml:
            push(ml)
        if named:
            push("本题材料里给出的量是：%s。各自按上面的式子算完再比，算到能分出大小就停。" % named_line())
        if named and re.search(r"比重|占比", kps):
            denom = max(named, key=lambda t: float(t[1]) if re.fullmatch(r"[\d.]+", t[1]) else 0)
            try:
                tot = float(denom[1])
            except ValueError:
                tot = 0
            if tot > 0:
                focus = [t for t in named
                         if t[0] in stem or len(_bigrams(stem) & _bigrams(t[0])) >= 2]
                if len(focus) < 2:
                    focus = named
                parts = ["%s %.1f%%" % (n, float(v) / tot * 100)
                         for n, v, u in focus if u == denom[2] and (n, v) != (denom[0], denom[1])]
                if parts:
                    push("以「%s %s%s」为整体，其余各项占比约：%s —— 大小顺序就是这个顺序。" % (
                        denom[0], denom[1], denom[2], "、".join(parts)))

    # ---------- ⑥ 数量关系：代入排除，引用解析里的方程和代入结果 ----------
    else:
        title = "代入排除 · 用选项倒推"
        if opts:
            push("四个选项是 %s —— 这题不用解方程，直接代。" % _opt_line(raw))
        elif raw:
            push("四个选项是 %s —— 先把每个选项读成具体数值再代。" % _opt_line(raw, 14))
        lines = _exp_lines(q, r"[=＝]|代入|设", 2, 58)
        if lines:
            push("解析列出的式子/代入过程：%s。" % "；".join(lines))
        push("代入顺序：问「最少/至少」从小到大代，问「最多/至多」从大到小代；"
             "整数、能整除的选项优先代，代一个排除一片。")

    # ---------- 公共尾巴：定位数据 + 解析中间结果 ----------
    if facts and mode != "auto":
        outs.insert(0, "先用材料里的这句定位：%s。" % " ／ ".join(facts))
    if calcs and mode != "auto" and not (mode == "div" and len(calcs) >= 3):
        push("解析里已经算出的中间结果：%s。" % "；".join(calcs))
    if "增长量" in stem and re.search(r"\d+(?:\.\d+)?\s*%", stem):
        push("求增长量时把增长率化成 1/n，增长量 = 现期 ÷ (n+1)，比「现期×r/(1+r)」好算得多。")

    return {"title": title, "steps": outs}


def _q_analysis(q):
    """一道错题的结构化诊断：怎么做 / 你选的项错在哪 / 正确答案依据 / 干扰项 / 易错点。

    - 组合选择题：按解析里的逐条定性重新算排除过程，不整段照抄；
    - 其余题型：给可执行的解法步骤，原文只作为「依据 / 关键线索」摘录。
    """
    if _is_combo(q):
        pack = _q_combo_pack(q)
        pack["eyes"] = _eyes(q)
        pack["fast"] = _fast(q)
        return pack
    ans = (q.get("answer") or "").strip().upper()
    ua = (q.get("userAnswer") or "").strip().upper()
    notes = _option_notes(q)
    opt_text = {}
    for o in q.get("options") or []:
        k = (o.get("key") or "").strip().upper()
        if k:
            opt_text[k] = o.get("text") or ""

    def _strip_prefix(letter, text):
        if not text:
            return ""
        t = re.sub(r"^[\s，,。；;：:“”\"'’、]*", "", text)
        t = re.sub(r"^%s\s*项\s*[：:，,]?\s*" % re.escape(letter), "", t)
        return re.sub(r"^[\s：:，,]+", "", t)

    right_reason = _strip_prefix(ans, notes.get(ans, ""))
    your_note = _strip_prefix(ua, notes.get(ua, ""))
    wrong_reason = your_note if (ua and _verdict(notes.get(ua, "")) == "wrong") else ""

    # 易错点：言语题先用「你选的那项为什么错」的口径，再看全部选项说明；
    # 其他模块（常识/数量/资料）解析里的措辞容易误伤（比如引文里出现「程度」），直接按知识点标签走。
    tags = _q_kps(q)
    verbal = ("言语" in (q.get("module") or "")
              or any(("填空" in t or "成语" in t or "实词" in t) for t in tags))
    name, fix = _rule_for(wrong_reason) if verbal else (None, None)
    if not name and verbal:
        name, fix = _rule_for(" ".join(notes.values()))
    if not name:
        for tag in tags:
            name, fix = _rule_for(tag)
            if name:
                break
    if not name:
        name, fix = (tags[0] if tags else "考点不熟"), ""

    trap = None
    stem = q.get("stem") or ""
    if _NEG_RE.search(stem) and (not ua or _verdict(notes.get(ua, "")) == "right"):
        trap = {
            "name": "审题：选非题", "kind": "stem",
            "fix": "题干问的是「错误 / 不属于 / 不能」的那一项。先把四个选项逐个判对错，再挑被否掉的那一个；表述正确的选项再顺眼也不能选。",
            "evidence": ("你选的 %s 解析认定是对的：%s" % (ua, _trim(your_note, 70))) if your_note else "",
        }
    if trap is None:
        trap = {"name": name, "kind": "tag" if fix else "kp", "fix": fix, "evidence": ""}

    distractors = []
    for key, note in notes.items():
        if key in (ans, ua):
            continue
        distractors.append({"key": key, "text": opt_text.get(key, ""),
                            "note": _strip_prefix(key, note)})
    # 解析只有一句「比较可知…排除A、B…排除C」时，三个干扰项会挂着同一段话，
    # 和上面「正确答案的依据」完全重复——这种空壳条目直接去掉，别占版面
    _norm = lambda s: re.sub(r"[\s，。；：、,.;:]+", "", s or "")
    _rr = _norm(right_reason)
    distractors = [d for d in distractors
                   if _norm(d["note"]) and _norm(d["note"]) != _rr]
    distractors.sort(key=lambda x: x["key"])

    calc = _calc_for(q)
    method = _method(q)
    method["concrete"] = False
    # 有逐题拆解缓存就优先用它，步骤里带本题真实数据（所有模块通用）
    sc = _steps_cache()
    hit = None
    for k in (q.get("id"), q.get("qid")):
        if k and sc.get(str(k)):
            hit = sc[str(k)]
            break
    if hit and hit.get("steps"):
        steps = []
        for s in hit["steps"]:
            d = (s.get("d") or "").strip()
            if not d:
                continue
            t = (s.get("t") or "").strip()
            steps.append("【%s】%s" % (t, d) if t else d)
        if steps:
            method = {"title": "这道题怎么做 · 按本题数据一步步算", "steps": steps, "concrete": True}
    reason = _trim_tex(right_reason, 340 if "$" in right_reason else 200)
    if calc and reason:
        # 解析里的公式大多是 latex 图片，摘出来只剩「可列式：　，解得　」，指一下下面的代入过程
        reason = reason.rstrip("。…；; ") + "；具体代入过程见下方「正确答案 %s 具体怎么算」。" % ans
    return {
        "answer": ans, "userAnswer": ua,
        "yourText": opt_text.get(ua, ""), "rightText": opt_text.get(ans, ""),
        "steps": _steps(q), "method": method, "statements": [],
        "eyes": _eyes(q), "fast": _fast(q), "rightCalc": calc,
        "rightReason": reason,
        "wrongReason": _trim_tex(wrong_reason, 200), "yourNote": _trim_tex(your_note, 200),
        "trap": trap, "distractors": distractors,
    }


def _runs(idxs):
    """给一串升序题号，返回最长的连续段 (起, 止, 长度)。"""
    best = None
    start = prev = None
    run = 0
    for i in idxs:
        if prev is not None and i == prev + 1:
            run += 1
        else:
            run = 1
            start = i
        if best is None or run > best[2]:
            best = (start, i, run)
        prev = i
    return best


def mock_module_detail(mid, module):
    """单个模块的下钻数据：错题相同点 + 未掌握知识点 + 错题清单。"""
    raw = _mock_by_id(mid)
    if not raw:
        return {"ok": False, "detail": "模考不存在：%s" % mid}
    module = (module or "").strip()
    qs = [q for q in raw["_questions"] if (q.get("module") or "") == module]
    if not qs:
        return {"ok": False, "detail": "这套卷里没有「%s」模块" % (module or "空")}

    qs.sort(key=lambda q: q.get("index") or 0)
    wrongs = [q for q in qs if q.get("correct") is False]
    rights = [q for q in qs if q.get("correct") is not False]
    n, w = len(qs), len(wrongs)
    first_idx = qs[0].get("index") or 0

    # 目标分 / 可提分沿用「模块诊断」那张卡的口径，两处不能算出两个数
    plan_mod = {}
    for m in mock_plan(raw)["modules"]:
        if m["name"] == module:
            plan_mod = m
            break

    # ---- 模块内知识点统计 ----
    kp = {}
    for q in qs:
        bad = q.get("correct") is False
        for k in _q_kps(q):
            s = kp.setdefault(k, {"name": k, "total": 0, "wrong": 0, "idx": [], "all": []})
            s["total"] += 1
            s["all"].append(q.get("index"))
            if bad:
                s["wrong"] += 1
                s["idx"].append(q.get("index"))
    kp_rows = []
    for s in kp.values():
        if s["wrong"] <= 0:
            continue
        good = s["total"] - s["wrong"]
        acc = round(good * 100 / s["total"])
        kp_rows.append({
            "name": s["name"], "total": s["total"], "wrong": s["wrong"], "good": good,
            "accuracy": acc,
            "status": "未掌握" if good == 0 else ("薄弱" if acc < 50 else "半掌握"),
            "indexes": sorted(s["idx"]), "all_indexes": sorted(s["all"]),
        })
    # 先按错题数排（决定扣分），同数量再让「一道没对」的排前面，最后看正确率
    kp_rows.sort(key=lambda x: (-x["wrong"], 0 if x["good"] == 0 else 1, x["accuracy"]))

    traits = []
    picked = set()

    # ① 知识点集中 / 整块全错
    # 「整块没对」要求这个知识点本身有 3 道以上，2 道全错更像偶然，不值得当规律讲
    strong = [k for k in kp_rows if k["wrong"] >= 2]
    told = 0
    for k in strong:
        if told >= 2:
            break
        if k["name"] in picked:
            continue
        share = k["wrong"] / w if w else 0
        if k["good"] == 0 and k["total"] >= 3:
            picked.add(k["name"])
            told += 1
            traits.append({
                "kind": "kp_all_wrong", "label": "整块没对", "tagCls": "danger",
                "text": "「%s」本卷 %d 道题一道没对（第 %s 题）"
                        % (k["name"], k["total"], "、".join(str(i) for i in k["indexes"])),
                "hits": k["total"], "of": k["total"],
            })
        elif share >= 0.3:
            picked.add(k["name"])
            told += 1
            traits.append({
                "kind": "kp", "label": "错题集中", "tagCls": "warn",
                "text": "%d 道错题里有 %d 道落在「%s」，这个知识点本卷 %d 题你对了 %d 题"
                        % (w, k["wrong"], k["name"], k["total"], k["good"]),
                "hits": k["wrong"], "of": w,
            })

    # ② 材料类型（资料分析的「统计表 / 综合资料」这类标签）
    mat = {}
    for q in wrongs:
        for k in _q_kps(q):
            if k in MATERIAL_KP:
                mat[k] = mat.get(k, 0) + 1
    if mat and w >= 3:
        name, cnt = max(mat.items(), key=lambda x: x[1])
        if cnt >= 3 and cnt >= w * 0.5 and name not in picked:
            traits.append({
                "kind": "material", "label": "材料类型", "tagCls": "purple",
                "text": "%d 道错题里有 %d 道是「%s」材料" % (w, cnt, name),
                "hits": cnt, "of": w,
            })

    # ③ 连错
    best = _runs(sorted(q.get("index") or 0 for q in wrongs))
    if best and best[2] >= 3:
        traits.append({
            "kind": "run", "label": "连续错", "tagCls": "danger",
            "text": "第 %d–%d 题连错 %d 道（这一段一道没对）" % (best[0], best[1], best[2]),
            "hits": best[2], "of": w,
        })

    # ④ 模块内位置：错题是不是扎堆在前半段 / 后半段
    if w >= 4 and n >= 8:
        posn = [(q.get("index") or 0) - first_idx for q in wrongs]
        front = sum(1 for p in posn if p < n / 2.0)
        half = n // 2
        if front >= w * 0.7:
            traits.append({
                "kind": "front", "label": "前半段", "tagCls": "warn",
                "text": "%d 道错题有 %d 道落在模块前半段（第 %d–%d 题）"
                        % (w, front, first_idx, first_idx + half - 1),
                "hits": front, "of": w,
            })
        elif (w - front) >= w * 0.7:
            traits.append({
                "kind": "back", "label": "后半段", "tagCls": "warn",
                "text": "%d 道错题有 %d 道落在模块后半段（第 %d–%d 题）"
                        % (w, w - front, first_idx + half, first_idx + n - 1),
                "hits": w - front, "of": w,
            })

    # ⑤ 题干长度：错题是不是明显更长（长材料没读完）或更短
    if w >= 3 and len(rights) >= 3:
        lw = sum(_q_len(q) for q in wrongs) / float(w)
        lr = sum(_q_len(q) for q in rights) / float(len(rights))
        if lr >= 60:
            ratio = lw / lr
            if ratio >= 1.25:
                traits.append({
                    "kind": "long", "label": "长题失分", "tagCls": "warn",
                    "text": "错题的题干+材料平均 %d 字，答对的 %d 字（长 %d%%）"
                            % (lw, lr, round((ratio - 1) * 100)),
                    "hits": None, "of": None,
                })
            elif ratio <= 0.8:
                traits.append({
                    "kind": "short", "label": "短题失分", "tagCls": "warn",
                    "text": "错题的题干+材料平均 %d 字，答对的 %d 字（短 %d%%）"
                            % (lw, lr, round((1 - ratio) * 100)),
                    "hits": None, "of": None,
                })

    # ⑥ 用时：这块到底花没花时间
    ch = {}
    for c in raw.get("chapters") or []:
        if (c.get("name") or "") == module:
            ch = c
            break
    elapsed = ch.get("elapsedTime") or 0
    preset = ch.get("presetTime") or 0
    used_pct = round(elapsed * 100.0 / preset) if preset else None
    if preset and n:
        per = round(elapsed / float(n))
        per_preset = round(preset / float(n))
        if used_pct is not None and used_pct <= 65:
            traits.append({
                "kind": "time_low", "label": "时间没花", "tagCls": "danger",
                "text": "整个模块只用了限时的 %d%%：平均 %d 秒/题，限时 %d 秒/题"
                        % (used_pct, per, per_preset),
                "hits": None, "of": None,
            })
        elif used_pct is not None and used_pct >= 105:
            traits.append({
                "kind": "time_over", "label": "超时", "tagCls": "warn",
                "text": "整个模块用了限时的 %d%%：平均 %d 秒/题，限时 %d 秒/题"
                        % (used_pct, per, per_preset),
                "hits": None, "of": None,
            })

    # ⑦ 同一个干扰项带走（只有报告回传了 userAnswer 才算得出来）
    picks = [q.get("userAnswer") for q in wrongs if (q.get("userAnswer") or "").strip()]
    if picks:
        cnt = {}
        for p in picks:
            cnt[p] = cnt.get(p, 0) + 1
        letter, c = max(cnt.items(), key=lambda x: x[1])
        if c >= 3 and c >= w * 0.4:
            traits.append({
                "kind": "pick", "label": "同一干扰项", "tagCls": "danger",
                "text": "%d 道错题里有 %d 道都选了 %s" % (w, c, letter),
                "hits": c, "of": w,
            })

    # 呈现顺序：先「错在哪些点」，再「时间花没花」，最后才是位置/长度这类弱信号
    ORDER = {"pick": 0, "kp": 1, "kp_all_wrong": 2, "material": 3, "time_low": 4,
             "run": 5, "time_over": 6, "front": 7, "back": 7, "long": 8, "short": 8}
    traits.sort(key=lambda t: ORDER.get(t["kind"], 9))

    # ---- 逐题精讲：思路 / 你选的项错在哪 / 正确答案依据 / 干扰项 / 易错点 ----
    wrong_payload = []
    for q in wrongs:
        a = _q_analysis(q)
        wrong_payload.append({
            "index": q.get("index"), "answer": a["answer"],
            "userAnswer": a["userAnswer"],
            "knowledge": "、".join(_q_kps(q)[:3]),
            "stem": (_trim(q.get("stem") or "", 120)),
            "answerTime": q.get("answerTime"),
            "yourText": a["yourText"], "rightText": a["rightText"],
            "steps": a["steps"], "method": a["method"],
            "statements": a["statements"],
            "eyes": a.get("eyes") or [], "fast": a.get("fast"),
            "rightReason": a["rightReason"], "rightCalc": a.get("rightCalc"),
            "wrongReason": a["wrongReason"], "yourNote": a["yourNote"],
            "trap": a["trap"], "distractors": a["distractors"],
            "options": [{"key": (o.get("key") or "").strip().upper(),
                         "text": o.get("text") or ""} for o in (q.get("options") or [])],
        })

    # 易错点聚合：同一个易错点栽了几道、分别是哪几题、有没有典型原话
    trap_map = {}
    for a in wrong_payload:
        tr = a.get("trap") or {}
        name = tr.get("name") or ""
        if not name:
            continue
        g = trap_map.setdefault(name, {
            "name": name, "fix": tr.get("fix") or "", "kind": tr.get("kind"),
            "count": 0, "indexes": [], "examples": [],
        })
        g["count"] += 1
        g["indexes"].append(a["index"])
        eg = a.get("wrongReason") or tr.get("evidence") or ""
        if eg and len(g["examples"]) < 2:
            g["examples"].append({"index": a["index"], "text": _trim(eg, 90)})
    traps = sorted(trap_map.values(), key=lambda x: (-x["count"], x["indexes"][0]))[:6]

    # 干扰项分布：你勾了哪个字母、各错几次（只有报告回传了选项才算得出来）
    dmap = {}
    for a in wrong_payload:
        key = a.get("userAnswer") or ""
        if not key:
            continue
        d = dmap.setdefault(key, {"key": key, "count": 0, "indexes": [],
                                  "text": a.get("yourText") or ""})
        d["count"] += 1
        d["indexes"].append(a["index"])
    distractors = sorted(dmap.values(), key=lambda x: (-x["count"], x["key"]))[:3]

    acc = round((n - w) * 100 / n) if n else 0
    head = "本模块 %d 题对 %d 题（%d%%%s）。" % (
        n, n - w, acc, "，目标 %s%%" % plan_mod.get("target") if plan_mod.get("target") else "")
    strong_traps = [t for t in traps if t["count"] >= 2][:2]
    if not w:
        summary = head + "全对，直接去下一模块。"
    elif strong_traps:
        summary = head + "%d 道错题里，最集中的易错点是 %s。" % (
            w, "、".join("%s %d 道" % (t["name"], t["count"]) for t in strong_traps))
    else:
        summary = head + "%d 道错题没有明显共性，按下面的逐题思路过一遍比硬找规律有效。" % w
    if best and best[2] >= 3:
        summary += "第 %d–%d 题连错 %d 道，先把这一段重做一遍。" % (best[0], best[1], best[2])

    signals = [t for t in traits if t["kind"] in ("run", "front", "back", "long", "short",
                                                  "time_low", "time_over")]

    return {
        "ok": True, "module": module, "mockId": raw["_id"], "mockName": raw["_name"],
        "questionCount": n, "correctCount": n - w, "wrongCount": w,
        "accuracy": acc,
        "target": plan_mod.get("target"), "gap": plan_mod.get("gap"),
        "potential": plan_mod.get("potential"),
        "summary": summary,
        "signals": signals,
        "traps": traps, "distractors": distractors,
        "knowledge": kp_rows[:12],
        "no_pick": not picks,
        "pickCount": len(picks),
        "expCount": sum(1 for q in qs if q.get("explanation")),
        "time": {"elapsed": elapsed, "preset": preset, "usedPct": used_pct,
                 "perQuestion": round(elapsed / float(n)) if n else 0},
        "wrongs": wrong_payload,
    }


# ---------------------------------------------------------------- 专项：资料分析 / 数量关系
# 知识点清单在 data/gongkao/study/kp_catalog.json（手工整理，来源写在文件里）。
# 「错题考了哪些知识点」直接用粉笔模考题上的 knowledge 标签，落到目录里的哪一组由 _kp_group 决定。
CATALOG_PATH = os.path.join(STUDY_DIR, "kp_catalog.json")
STEPS_PATH = os.path.join(STUDY_DIR, "steps_cache.json")
_cat_cache = {"key": None, "data": None}

# 粉笔给资料分析打的标签里混着「材料类型」，那不是考点，归类时跳过
MATERIAL_TAGS = {"文字资料", "表格资料", "图形资料"}
_TAG_ALIAS = {"综合资料": "综合"}


def kp_catalog():
    key = _mtime(CATALOG_PATH)
    if _cat_cache["key"] == key and _cat_cache["data"] is not None:
        return _cat_cache["data"]
    try:
        with open(CATALOG_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    _cat_cache["key"] = key
    _cat_cache["data"] = data
    return data


def _kp_group(groups, tags):
    """标签 → 目录里的组名。按匹配到的关键词长度取最长：
    否则「增长量」会被「增长率」的 match「增长」抢走。一条都匹配不上就返回 None。"""
    best, best_len = None, 0
    for t in tags:
        t = str(t or "").strip()
        if not t or t in MATERIAL_TAGS:
            continue
        t = _TAG_ALIAS.get(t, t)
        for g in groups:
            for kw in [g.get("name")] + list(g.get("match") or []):
                if kw and kw in t and len(kw) > best_len:
                    best, best_len = g["name"], len(kw)
    return best


def _mock_questions(mid=""):
    raw = _mock_by_id(mid) if mid else (mock_papers()[0] if mock_papers() else None)
    return raw


def _q_tags(q):
    k = q.get("knowledge")
    if isinstance(k, list):
        return [x for x in k if x]
    return [x for x in str(k or "").split("、") if x]


def topic_overview(module, mid=""):
    """某模块的知识点清单 + 本次模考该模块的错题按知识点聚合。"""
    cat = kp_catalog()
    mod = (cat.get("modules") or {}).get(module)
    if not mod:
        return {"ok": False, "detail": "还没有「%s」的知识点清单" % module}
    raw = _mock_questions(mid)
    groups = mod.get("groups") or []
    qs = [q for q in ((raw or {}).get("_questions") or []) if q.get("module") == module]

    rows, kp_map = [], {}
    for q in qs:
        tags = _q_tags(q)
        group = _kp_group(groups, tags)
        right = q.get("correct") is True
        rows.append({
            "id": q.get("id"), "index": q.get("index"), "qid": q.get("qid"),
            "knowledge": tags, "group": group or "未归类",
            "stem": _fill_images(q), "material": q.get("material") or "",
            "options": q.get("options") or [], "answer": q.get("answer"),
            "userAnswer": q.get("userAnswer") or "", "correct": right,
            "explanation": q.get("explanation") or "",
        })
        if group:
            s = kp_map.setdefault(group, {"name": group, "total": 0, "wrong": 0, "indexes": []})
            s["total"] += 1
            if not right:
                s["wrong"] += 1
                s["indexes"].append(q.get("index"))

    wrong = [r for r in rows if not r["correct"]]
    kp_rows = [v for v in kp_map.values() if v["wrong"] > 0]
    kp_rows.sort(key=lambda x: (-x["wrong"], x["name"]))

    # 本次该模块的用时 / 限时，从模考报告的分模块统计里取
    used = preset = 0
    for m in ((_mock_brief(raw)["modules"] if raw else []) or []):
        if m.get("name") == module:
            used, preset = m.get("elapsedTime") or 0, m.get("presetTime") or 0
            break

    return {
        "ok": True,
        "module": module,
        "intro": mod.get("intro") or "",
        "sources": cat.get("sources") or [],
        "groups": groups,
        "mock": ({"id": raw["_id"], "name": raw["_name"],
                  "kind": "jam" if str(raw["_id"]).startswith("jam") else "exercise"} if raw else None),
        "stats": {
            "total": len(rows), "wrong": len(wrong),
            "accuracy": round((len(rows) - len(wrong)) * 100 / len(rows)) if rows else 0,
            "elapsed": used, "preset": preset,
            "perQuestion": round(used / len(rows)) if rows else 0,
        },
        "knowledge": kp_rows,
        "wrongs": wrong,
        "unmatched": [r["knowledge"] for r in rows if r["group"] == "未归类"][:5],
    }


_STEPS_MEM = {"mtime": 0, "data": {}}
_STEPS_LOCK = threading.Lock()


class _StepFileLock(object):
    """跨进程互斥：多个 python 进程同时调 explain_steps 时，避免互相覆盖缓存。"""

    def __init__(self, path=None):
        self.path = (path or STEPS_PATH) + ".lock"
        self.f = None

    def __enter__(self):
        try:
            import msvcrt
            self.f = open(self.path, "a+b")
            self.f.seek(0)
            msvcrt.locking(self.f.fileno(), msvcrt.LK_LOCK, 1)
        except Exception:
            # 拿不到锁（或非 Windows）就退化成进程内锁，宁可慢也别写坏文件
            if self.f:
                try:
                    self.f.close()
                except Exception:
                    pass
                self.f = None
        return self

    def __exit__(self, *a):
        if self.f:
            try:
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
            except Exception:
                pass
            try:
                self.f.close()
            except Exception:
                pass
            self.f = None
        return False


def _steps_cache():
    # 一页错题复盘会逐题查缓存，按 mtime 记一份内存副本，别每次都读盘
    try:
        mt = os.path.getmtime(STEPS_PATH)
    except OSError:
        return {}
    if _STEPS_MEM["mtime"] == mt:
        return _STEPS_MEM["data"]
    try:
        with open(STEPS_PATH, encoding="utf-8") as f:
            d = json.load(f)
        d = d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        d = {}
    _STEPS_MEM["mtime"] = mt
    _STEPS_MEM["data"] = d
    return d


def _steps_save(key, payload):
    # 多个进程会同时写：先拿跨进程文件锁，再从磁盘读最新一份合并，
    # 临时文件按 pid 区分，避免两个进程抢同一个 .tmp 把 JSON 写坏
    try:
        with _STEPS_LOCK, _StepFileLock():
            data = {}
            for _ in range(3):
                try:
                    with open(STEPS_PATH, encoding="utf-8") as f:
                        data = json.load(f)
                    data = data if isinstance(data, dict) else {}
                    break
                except (OSError, ValueError):
                    time.sleep(0.05)
                    data = dict(_STEPS_MEM["data"])
            data[key] = payload
            tmp = STEPS_PATH + ".%d.tmp" % os.getpid()
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            # 服务进程随时在读这个文件，Windows 下 replace 会被占用挡回来，
            # 重试几次别让整次保存静默丢掉
            for _ in range(10):
                try:
                    os.replace(tmp, STEPS_PATH)
                    break
                except OSError:
                    time.sleep(0.06)
            else:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                return False
            _STEPS_MEM["mtime"] = os.path.getmtime(STEPS_PATH)
            _STEPS_MEM["data"] = data
            return True
    except OSError:
        return False


_STEP_LINE = re.compile(r"^\s*(?:第\s*)?(\d{1,2})\s*[.、)）:：]\s*(.+)$")
_CIRCLED = "①②③④⑤⑥⑦⑧⑨"
# 草稿竖式里的行：纯数字 / 算式（48.2、- 19.4、0.225×3）或分隔线（------），都不是新步骤
_ARITH_LINE = re.compile(r"^[\d\s.\-+×xX÷*/=~－—]+$")
# 步骤正文里的除法式：672.8 ÷ 26748、672.8/26748、$672.8 \div 26748$
_DIV_EXPR = re.compile(r"(\d+(?:\.\d+)?)\s*(?:\\div|÷|/)\s*(\d+(?:\.\d+)?)")
# 已经补过的竖式行（竖式：/ 商 ≈ / 试商行），重跑时不再往里套竖式
_TRACE_LINE = re.compile(r"^\s*(?:竖式：|商 ≈|\d+ ÷ \d+ = \d+ …)")


def _div_trace(sa, sb):
    """给 a÷b 生成逐位试商的竖式过程（纯文本，和草稿纸一个风格）。

    先把两数同倍率化成整数，再一位一位试商：每行写「当前被除数 ÷ 除数 = 商 … 余」，
    商非零时附上「除数×商=积」的验算，最后给出商。算术是程序算的，不会错。
    """
    def _scale(s):
        if "." in s:
            i, f = s.split(".")
            return int(i + f or 0), len(f)
        return int(s), 0
    A, da = _scale(sa)
    B, db = _scale(sb)
    k = max(da, db)
    A *= 10 ** (k - da)
    B *= 10 ** (k - db)
    qi, rem = divmod(A, B)
    digits = 6 if qi == 0 else 3
    lines = ["  竖式：%s÷%s%s" % (sa, sb,
             " ＝ %d÷%d（同乘10%s）" % (A, B, ("^%d" % k) if k > 1 else "") if k else "")]
    cur, ds = rem, []
    for _ in range(digits):
        cur *= 10
        d, r = divmod(cur, B)
        ds.append(str(d))
        lines.append("    %d ÷ %d = %d … %d%s" % (
            cur, B, d, r, "   (%d×%d=%d)" % (B, d, B * d) if d else ""))
        cur = r
    lines.append("    商 ≈ %d.%s" % (qi, "".join(ds)))
    return lines


def _expand_divisions(steps):
    """模型写的「A ÷ B ≈ 结果」只有结果没有过程——把竖式补在算式那一行下面。

    同一道除法只补一次（草稿里补过，【计算】里再出现就不重复）；
    【代数据】是右栏数据来源，保持紧凑不插；除数太小（<100）的口算不插。
    """
    seen = set()
    for s in steps:
        if s.get("t") == "代数据":
            continue
        out, added = [], 0
        for ln in (s.get("d") or "").split("\n"):
            out.append(ln)
            if added >= 8 or _TRACE_LINE.match(ln):
                continue
            for m in _DIV_EXPR.finditer(ln):
                sa, sb = m.group(1), m.group(2)
                a, b = float(sa), float(sb)
                if not (1 <= a <= 1e9 and 100 <= b <= 1e9) or (sa, sb) in seen:
                    continue
                seen.add((sa, sb))
                out.extend(_div_trace(sa, sb))
                added += 1
                if added >= 8:
                    break
        s["d"] = "\n".join(out)
    return steps


def _parse_steps(text):
    """把模型输出拆成步骤。认「1. xxx」「① xxx」「1、【识别】xxx」三种写法。

    草稿竖式行（48.2、- 19.4、------）只是长得像步骤号，一律并进上一步；
    行首的减号是竖式的借位符号，不能当列表符号剥掉。
    """
    steps, kp = [], ""
    for raw in (text or "").splitlines():
        if _ARITH_LINE.match(raw.strip()) and steps:
            # 竖式 / 算式行：原样并进上一步（空格是位数对齐，必须保留）
            steps[-1]["d"] = ((steps[-1].get("d") or "") + "\n" + raw.rstrip()).strip("\n")
            continue
        line = raw.strip().replace("**", "").lstrip("-• ")
        if not line:
            continue
        if line.startswith("考点") or line.startswith("知识点"):
            kp = re.split(r"[:：]", line, 1)[-1].strip()
            continue
        # 小数（48.2）会被当成「步骤 48 + 内容 2」，这里排掉：步骤号后必须紧跟非纯数字正文
        m = _STEP_LINE.match(line)
        if m and re.fullmatch(r"[\d.]+", m.group(2).strip()):
            m = None
        if not m and line[0] in _CIRCLED:
            body = line[1:].strip(" .、:：")
            if body:
                steps.append(_split_title(body))
            continue
        if m:
            steps.append(_split_title(_dollar(m.group(2))))
        elif steps:
            # 模型常把代入式、竖式单独起一行，续到上一步，别当废话丢掉
            if "草稿" in (steps[-1].get("t") or ""):
                # 草稿是竖式，行首空格是位数对齐用的，必须原样保留
                steps[-1]["d"] = ((steps[-1].get("d") or "") + "\n" + raw.rstrip()).strip("\n")
            else:
                steps[-1]["d"] = ((steps[-1].get("d") or "") + " " + _dollar(line)).strip()
    return steps[:12], kp


def _dollar(text):
    """模型爱用 \\( \\) / \\[ \\] 包公式，前端只认 $ $，统一换掉。"""
    return (text or "").replace("\\[", "$").replace("\\]", "$") \
                       .replace("\\(", "$").replace("\\)", "$")


def _split_title(body):
    """「【列式】xxx」→ {t:'列式', d:'xxx'}；只有标签没正文也能认出来。"""
    m = re.match(r"^【(.{1,12}?)】\s*(.*)$", body)
    if m:
        return {"t": m.group(1), "d": m.group(2).strip()}
    return {"t": "", "d": body}


def explain_steps(mid, qid, force=False):
    """把一道题的官方解析拆成可执行的解题步骤（走模型，结果按题缓存）。"""
    raw = _mock_questions(mid)
    if not raw:
        return {"ok": False, "detail": "找不到这套模考"}
    q = None
    for x in raw["_questions"]:
        if str(x.get("qid")) == str(qid) or x.get("id") == qid:
            q = x
            break
    if not q:
        return {"ok": False, "detail": "这套模考里没有这道题"}

    key = str(q.get("id") or qid)
    cached = _steps_cache().get(key)
    if not force and cached and cached.get("steps"):
        return {"ok": True, "cached": True, "key": key,
                "steps": cached["steps"], "kp": cached.get("kp", ""), "model": cached.get("model", "")}

    opts = "\n".join("%s. %s" % (o.get("key"), o.get("text")) for o in (q.get("options") or []))
    tags = "、".join(_q_tags(q)) or "未标注"
    prompt = (
        "你是行测老师，正在给一个考生写这道题的「草稿纸级」解题过程，让他能照着一步步算出来。\n"
        "要求：\n"
        "1. 每行一步，格式严格为：数字. 【步骤名】具体内容。写 6-9 步，步骤名 2-4 字"
        "（识别题型 / 找公式 / 代数据 / 草稿 / 计算 / 排选项 / 定答案），"
        "最后一步必须是【定答案】，写明算出的是哪个选项。\n"
        "2. 数量关系、资料分析必须包含：\n"
        "   - 【找公式】先写清用的是哪个公式；\n"
        "   - 【代数据】把题干数字逐个对应进公式，写出完整代入式；\n"
        "   - 【草稿】这一行只写「草稿」两个字，下面的缩进行写真正的竖式："
        "纯文本、用空格按个位对齐、数字右对齐，加减乘除都要列竖式，"
        "除法写不出竖式就写「被除数 ÷ 除数 = 商」；这一块里不要用 LaTeX、不要写 $；\n"
        "   - 【计算】每一步都算出数值，不许跳步，最后落到选项。\n"
        "   - 混合增长率题（整体 = 两部分混合，求其中一部分或整体的增速）必须用「线段法」并演示全过程："
        "在【草稿】里用字符画一条线段（如 31.9%%──┬──54.4%%），两端各标一个部分的增速，"
        "混合增速夹在中间；写清口诀「距离与量成反比：量大的部分离混合值近，量小的离得远」；"
        "按两部分现期量之比把线段分段，算出混合增速偏离哪一端多少个百分点，得出结果。"
        "不许只写「由线段法可得」就跳到答案。\n"
        "3. 判断推理：翻译/真假/分析推理必须写逻辑式并代入条件；图形、定义、类比要写清判定规则，"
        "并逐项对照（A 项为什么排除、B 项为什么排除），相当于草稿上的排除过程。\n"
        "   图形推理特别要求——按官方解析的描述写过程：解析说求异就写清「哪几条线相同（去掉）、各自剩下哪几条线」；"
        "解析说旋转就写清「谁旋转、转多少度、转到什么位置」。不要自己想象图形长什么样，题目图形以原图为准，"
        "也不要用字符画图形（画错比不画更糟）。\n"
        "4. 除【草稿】竖式块外，所有公式、代入式、算式都用 LaTeX 包起来，例如 $r=\\frac{增长量}{基期量}$、"
        "$59464-5682=53782$；百分数写 $17\\%%$，乘除写 $\\times$、$\\div$。"
        "公式要单独成句，不要只写文字结论。\n"
        "5. 只用题目和官方解析里的数据，不得编造；解析里的公式图片用文字和 LaTeX 还原。"
        "单位换算必须写清进率（如 $1$ 泽字节 $=10^9$ 太字节、$1$ 亿 $=10^8$），"
        "算完用正确选项反查一遍，结果与正确选项对不上就重算，不许硬凑；"
        "核对放在心里做，最终只输出一次正确的推导，"
        "不要把算错、重来、自我怀疑写进步骤（开头补一句「代入前先核对谁大谁小」这类提醒即可）。\n"
        "7. 禁止用省略号、空白或「（公式图）」代替数字：每个算式都必须把真实数值代进去并算出结果；"
        "资料分析的趋势/排序题要把每个年份（每一项）的数值都算出来列在【草稿】里，再比较。\n"
        "8. 最后单独一行写：考点：<这道题考的具体考点>\n"
        "只输出步骤和考点，不要开场白。\n\n"
        "【模块】%s\n【考点标签】%s\n【题目】%s\n【选项】%s\n【正确答案】%s\n【官方解析】%s\n【材料数据】%s"
    ) % (q.get("module"), tags, q.get("stem"), opts, q.get("answer"),
         re.sub(r"!\[图片\]\([^)]*\)", "【公式】", q.get("explanation") or ""),
         (q.get("dataNote") or "（无，原题为图片材料，数据以官方解析中的数字为准）"))

    try:
        import article_writer as AW                                   # 延迟导入，避免循环依赖
        text, provider, model = AW._chat(
            [{"role": "user", "content": prompt}], 2400, temperature=0.15, timeout=180)
    except Exception as e:                                            # noqa: BLE001
        steps = _fallback_steps(q)
        return {"ok": bool(steps), "cached": False, "key": key, "steps": steps,
                "kp": tags, "model": "", "detail": "模型不可用（%s），按原文断句给出" % str(e)[:80]}

    steps, kp = _parse_steps(text)
    if not steps:
        steps = _fallback_steps(q)
        kp = kp or tags
    else:
        steps = _expand_divisions(steps)
    _steps_save(key, {"steps": steps, "kp": kp, "model": model,
                      "at": time.strftime("%Y-%m-%d %H:%M"), "by": provider})
    return {"ok": True, "cached": False, "key": key, "steps": steps, "kp": kp, "model": model}


def _fallback_steps(q):
    """模型挂了也不能空着：按解析里「；故正确答案」这类断句切，标题如实写成「原文」段。"""
    text = re.sub(r"!\[图片\]\([^)]*\)", "", q.get("explanation") or "")
    text = text.replace("\n", "")
    text = re.sub(r"故正确答案为[A-D].*$", "", text).strip()
    parts = [p.strip() for p in re.split(r"[；;]", text) if len(p.strip()) >= 4]
    if not parts:
        return []
    if len(parts) > 5:
        parts = parts[:4] + ["；".join(parts[4:])]
    return [{"t": "", "d": p} for p in parts]


def import_mock_wrong(mid, module=""):
    raw = _mock_by_id(mid)
    if not raw:
        return {"ok": False, "detail": "模考不存在"}
    st = state()
    now = time.time()
    added = 0
    for q in raw["_questions"]:
        if q.get("correct") is not False:
            continue
        if module and q.get("module") != module:
            continue
        w = st["wrong"].get(q["id"]) or {"count": 0}
        w["count"] = max(1, w.get("count", 0))
        # 模考里记了「你选了哪个」就带进错题本；模考大赛没这份数据时保留原来的
        w["last_choice"] = q.get("userAnswer") or w.get("last_choice") or ""
        w["last_ts"] = now
        w["done"] = False
        w["module"] = q.get("module")
        w["year"] = "模考"
        w["paper"] = raw["_name"]
        st["wrong"][q["id"]] = w
        added += 1
    _save_state(st)
    remain = len([w for w in st["wrong"].values() if not w.get("done")])
    return {"ok": True, "imported": added, "wrong_count": remain}


# ---------------------------------------------------------------- 同题型练习
# 粉笔模考的 knowledge 是细分题型（如「单定义-其他句式」），开源题库只有粗分类
#（如「定义判断」）。这里做一次归并，归并结果用于在题库里挑同题型的题。
_BANK_TOPIC_RULES = {
    "判断推理": [
        ("图形推理", ("图形", "规律", "重构", "截面", "视图", "立体", "六面体")),
        ("定义判断", ("定义",)),
        ("类比推理", ("类比", "逻辑关系", "语法关系", "语义关系", "对应关系")),
    ],
    "资料分析": [
        ("增长", ("增长", "基期", "现期", "同比", "环比")),
        ("比重", ("比重", "占比")),
        ("平均数", ("平均", "倍数")),
        ("综合", ("综合", "文字", "统计表", "统计图", "表格")),
    ],
    "言语理解与表达": [
        ("逻辑填空", ("填空",)),
        ("语句表达", ("排序", "语句", "接语", "下文", "衔接")),
    ],
    "常识判断": [
        ("法律常识", ("法",)),
        ("地理国情", ("地理", "国情", "自然")),
        ("科技常识", ("物理", "化学", "生物", "科技", "生活", "医学", "航天", "军事")),
        ("经济常识", ("经济",)),
    ],
    "政治理论": [
        ("时事政治", ("时事",)),
        ("马克思主义", ("哲学", "唯物", "马克思")),
        ("毛中特", ("毛中特", "毛泽东", "邓小平")),
    ],
}
_BANK_TOPIC_DEFAULT = {
    "判断推理": "逻辑判断", "资料分析": "综合", "言语理解与表达": "片段阅读",
    "常识判断": "人文常识", "政治理论": "新思想", "数量关系": "数学运算",
}


def _bank_topic(module, topics):
    text = " ".join([t for t in (topics or []) if t])
    for topic, keys in (_BANK_TOPIC_RULES.get(module) or []):
        for k in keys:
            if k in text:
                return topic
    return _BANK_TOPIC_DEFAULT.get(module, "")


def similar_practice(qid, n=5):
    """按模考题的题型，从开源题库里挑同题型练习题（不返回答案）。"""
    q = _find_question(qid)
    if not q:
        return {"ok": False, "detail": "题目不存在"}
    module = q.get("module") or ""
    topics = q.get("knowledge") or []
    if isinstance(topics, str):
        topics = [x for x in re.split(r"[、,，/]", topics) if x]
    bank_topic = _bank_topic(module, topics)
    rows = [r for r in questions() if r.get("usable", True) and r.get("module") == module]
    matched = [r for r in rows if bank_topic and r.get("knowledge") == bank_topic]
    basis = "knowledge"
    if not matched:
        matched, basis = rows, "module"
    st = state()
    done = {a.get("qid") for a in st["answers"]}
    fresh = [r for r in matched if r.get("id") not in done]
    pool = fresh or matched
    n = max(1, min(int(n or 5), 20))
    picks = random.sample(pool, min(n, len(pool))) if pool else []
    return {
        "ok": True, "qid": qid, "module": module,
        "topic": topics[0] if topics else "",
        "bank_topic": bank_topic if basis == "knowledge" else "",
        "basis": basis, "total": len(matched), "unseen": len(fresh),
        "items": [_public_question(r) for r in picks],
    }


# ---------------------------------------------------------------- 学习状态

def _default_state():
    return {"answers": [], "wrong": {}, "reads": {}, "notes": {}, "plan": {
        "daily_questions": 20, "exam_date": "", "updated_at": "",
    }}


def state():
    mt = _mtime(STATE_PATH)
    cached_mt, st = _cache["state"]
    if cached_mt == mt and mt is not None:
        return st
    st = _default_state()
    if mt is not None:
        try:
            with open(STATE_PATH, encoding="utf-8") as f:
                loaded = json.load(f)
            for k in ("answers", "wrong", "reads", "notes", "plan"):
                if k in loaded:
                    if k == "plan" and isinstance(loaded[k], dict):
                        st[k].update(loaded[k])
                    else:
                        st[k] = loaded[k]
        except (OSError, ValueError):
            pass
    _cache["state"] = (mt, st)
    return st


def _save_state(st):
    os.makedirs(STUDY_DIR, exist_ok=True)
    if len(st["answers"]) > ANSWER_KEEP:
        st["answers"] = st["answers"][-ANSWER_KEEP:]
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, STATE_PATH)
    _cache["state"] = (_mtime(STATE_PATH), st)


def note_get(qid):
    """单题笔记：错题复盘里自己记下来的东西，按题目 id 存。"""
    qid = (qid or "").strip()
    return {"ok": True, "id": qid, "text": (state().get("notes") or {}).get(qid, "")}


def note_save(qid, text):
    qid = (qid or "").strip()
    if not qid:
        return {"ok": False, "detail": "缺少题目 id"}
    st = state()
    notes = st.setdefault("notes", {})
    text = (text or "").strip()
    if text:
        notes[qid] = text[:4000]
    else:
        notes.pop(qid, None)
    _save_state(st)
    return {"ok": True, "id": qid, "text": notes.get(qid, "")}


# ---------------------------------------------------------------- 资料库

def _material_brief(m):
    return {k: m.get(k) for k in ("id", "source", "category", "title", "date", "summary", "url")}


def categories():
    st = state()
    counts = {}
    for m in materials():
        c = m.get("category") or "未分类"
        counts[c] = counts.get(c, 0) + 1
    return [{"name": k, "count": v} for k, v in sorted(counts.items(), key=lambda x: -x[1])]


def list_materials(category="", q="", page=1, size=20):
    rows = materials()
    if category:
        rows = [m for m in rows if m.get("category") == category]
    q = (q or "").strip().lower()
    if q:
        rows = [m for m in rows if q in (m.get("title", "") + " " + m.get("summary", "")
                                         + " " + " ".join(m.get("content") or [])).lower()]
    rows = sorted(rows, key=lambda m: m.get("date", ""), reverse=True)
    total = len(rows)
    size = max(1, min(100, int(size or 20)))
    pages = max(1, (total + size - 1) // size)
    page = max(1, min(pages, int(page or 1)))
    start = (page - 1) * size
    items = []
    for m in rows[start:start + size]:
        b = _material_brief(m)
        b["excerpt"] = (m.get("summary") or (m.get("content") or [""])[0])[:120]
        b["paragraphs"] = len(m.get("content") or [])
        items.append(b)
    return {"ok": True, "items": items, "total": total, "page": page,
            "size": size, "pages": pages, "categories": categories()}


def get_material(mid):
    for m in materials():
        if m.get("id") == mid:
            st = state()
            st["reads"][mid] = time.strftime("%Y-%m-%d %H:%M")
            _save_state(st)
            return {"ok": True, "material": m,
                    "prev": _neighbor(m, -1), "next": _neighbor(m, 1)}
    return {"ok": False, "detail": "资料不存在"}


def _neighbor(m, step):
    rows = sorted(materials(), key=lambda x: x.get("date", ""), reverse=True)
    same = [x for x in rows if x.get("category") == m.get("category")]
    for i, x in enumerate(same):
        if x.get("id") == m.get("id"):
            j = i + step
            if 0 <= j < len(same):
                b = _material_brief(same[j])
                return b
    return None


# ---------------------------------------------------------------- 题库 / 刷题

MODULE_ORDER = ["政治理论", "常识判断", "言语理解与表达", "数量关系", "判断推理", "资料分析"]


def _module_rank(name):
    for i, m in enumerate(MODULE_ORDER):
        if m in (name or ""):
            return i
    return 99


def modules():
    counts = {}
    for q in questions():
        if not q.get("usable", True):
            continue
        m = q.get("module") or "未分类"
        counts[m] = counts.get(m, 0) + 1
    return [{"name": k, "count": v}
            for k, v in sorted(counts.items(), key=lambda x: (_module_rank(x[0]), x[0]))]


def years():
    counts = {}
    for q in questions():
        if not q.get("usable", True):
            continue
        y = str(q.get("year") or "")
        if y:
            counts[y] = counts.get(y, 0) + 1
    return [{"name": k, "count": v} for k, v in sorted(counts.items(), reverse=True)]


def regions():
    """题库里的地区分布（只统计有 region 的题，用于刷题页「只看某地真题」）。"""
    counts = {}
    for q in questions():
        if not q.get("usable", True):
            continue
        r = q.get("region") or ""
        if r:
            counts[r] = counts.get(r, 0) + 1
    return [{"name": k, "count": v} for k, v in sorted(counts.items(), key=lambda x: -x[1])]


def scorelines(region="北京"):
    """北京市考官方「笔试合格分数线」（分层）。

    数据由 tools/import_bj_scorelines.py 生成，每年度带公告标题 + 链接 + 公布日期。
    这里只做读取和结构兜底 —— 不在这里算任何「预测分数线」。
    """
    empty = {"ok": False, "region": region, "count": 0, "years": [],
             "tiers": [], "detail": "尚未导入合格线（先跑 tools/import_bj_scorelines.py）"}
    if not os.path.isfile(SCORELINES_PATH):
        return empty
    mt = _mtime(SCORELINES_PATH)
    cached_mt, data = _cache.get("scorelines", (None, None))
    if cached_mt != mt or data is None:
        try:
            with open(SCORELINES_PATH, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return empty
        _cache["scorelines"] = (mt, data)
    if region and data.get("region") and region != data["region"]:
        out = dict(empty)
        out["detail"] = "当前只导入了%s的合格线" % data.get("region")
        out["available_region"] = data.get("region")
        return out
    out = dict(data)
    out["ok"] = True
    out["count"] = len(out.get("years") or [])
    return out


def _json_file(path):
    """带 mtime 缓存的 json 读取（大文件别每次请求都重读：京考 1.5MB / 国考 1.7MB）。"""
    if not os.path.isfile(path):
        return None
    mt = _mtime(path)
    key = "json:" + path
    cached_mt, data = _cache.get(key, (None, None))
    if cached_mt != mt or data is None:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        _cache[key] = (mt, data)
    return data


def interview_summary():
    """进面分库概览：京考三年 + 国考 2026（两份分别来自不同文件）。"""
    bj = _json_file(BJ_SCORES_PATH) or {}
    gk = _json_file(GK_SCORES_PATH) or {}
    bj_years = bj.get("years") or []
    return {
        "ok": True,
        "bj": {
            "ready": bool(bj),
            "count": bj.get("count", 0),
            "source": bj.get("source"),
            "field_note": bj.get("field_note"),
            "updated_at": bj.get("updated_at"),
            "years": [{"year": y["year"], "total": y["total"], "scored": y["scored"],
                       "empty": y["empty"], "dist": y["dist"],
                       "by_level": y.get("by_level") or [],
                       "by_district": y.get("by_district") or [],
                       "by_category": y.get("by_category") or []} for y in bj_years],
        },
        "gk": {
            "ready": bool(gk),
            "year": gk.get("year"),
            "count": gk.get("count", 0),
            "org_count": gk.get("org_count", 0),
            "people": gk.get("people", 0),
            "dist": gk.get("dist"),
            "source": gk.get("source"),
            "updated_at": gk.get("updated_at"),
            "by_org": (gk.get("by_org") or [])[:15],
        },
        "fenbi": fenbi_summary(),
    }


def _paginate(rows, page, size):
    try:
        page = max(1, int(page or 1))
    except (TypeError, ValueError):
        page = 1
    try:
        size = min(200, max(5, int(size or 30)))
    except (TypeError, ValueError):
        size = 30
    total = len(rows)
    pages = max(1, (total + size - 1) // size)
    page = min(page, pages)
    return rows[(page - 1) * size: page * size], {"total": total, "page": page, "pages": pages, "size": size}


def interview_bj(year="", level="", q="", page=1, size=30):
    """京考岗位进面分（2024/2025/2026）。

    `empty=true` 的岗位当年「无人进面」，分数是 None —— 排序时压到最后，
    前端显示「无人进面」，绝不显示 0。
    """
    d = _json_file(BJ_SCORES_PATH)
    if not d:
        return {"ok": False, "detail": "进面分未导入（先跑 tools/import_bj_interview_scores.py）"}
    rows = list(d.get("positions") or [])
    years = [y["year"] for y in (d.get("years") or [])]
    if year:
        rows = [r for r in rows if str(r.get("year")) == str(year)]
    if level:
        rows = [r for r in rows if r.get("level") == level]
    if q:
        k = q.strip().lower()

        def hit(r):
            return k in (r.get("unit") or "").lower() or k in (r.get("position") or "").lower() \
                or k in (r.get("dept") or "").lower() or k in (r.get("code") or "")
        rows = [r for r in rows if hit(r)]
    # 年度倒序 + 进面分从高到低；无人进面排最后
    rows.sort(key=lambda r: (-int(r.get("year") or 0),
                             r.get("score") is None,
                             -(r.get("score") or 0)))
    items, meta = _paginate(rows, page, size)
    levels = sorted({r.get("level") for r in (d.get("positions") or []) if r.get("level")})
    return {"ok": True, "items": items, "years": years, "levels": levels,
            "count": len(rows), **meta}


def interview_gk(q="", sort="score", page=1, size=30):
    """国考 2026 岗位级进面分（由官方面试名单聚合，无个人信息）。"""
    d = _json_file(GK_SCORES_PATH)
    if not d:
        return {"ok": False, "detail": "国考面试名单未导入（先跑 tools/import_gk_interview_2026.py）"}
    rows = list(d.get("positions") or [])
    if q:
        k = q.strip().lower()

        def hit(r):
            return k in (r.get("org") or "").lower() or k in (r.get("bureau") or "").lower() \
                or k in (r.get("position") or "").lower() or k in (r.get("code") or "")
        rows = [r for r in rows if hit(r)]
    if sort == "people":
        rows.sort(key=lambda r: (-(r.get("people") or 0), -(r.get("min_score") or 0)))
    else:
        rows.sort(key=lambda r: (r.get("min_score") is None, -(r.get("min_score") or 0)))
    items, meta = _paginate(rows, page, size)
    return {"ok": True, "items": items, "count": len(rows),
            "year": d.get("year"), "dist": d.get("dist"), "org_count": d.get("org_count"), **meta}


def fenbi_bj(q="", system="", sort="approved", page=1, size=30):
    """粉笔 2027 京考职位库（当前在招）—— 过审人数是报名期实时值。

    粉笔的「历年进面分」在详情接口里是**所属系统口径**（systemValue），
    不是岗位级，所以这里只把它当参考列挂在行上，字段名用 sys_scores 区分开。
    """
    d = _json_file(FENBI_BJ_PATH)
    if not d:
        return {"ok": False,
                "detail": "粉笔职位库未抓取（先跑 tools/fetch_fenbi_positions.py --detail）"}
    rows = list(d.get("items") or [])
    if system:
        rows = [r for r in rows if (r.get("system") or "") == system]
    if q:
        k = q.strip().lower()

        def hit(r):
            return (k in (r.get("department") or "").lower()
                    or k in (r.get("position") or "").lower()
                    or k in (r.get("system") or "").lower()
                    or k in (r.get("code") or ""))
        rows = [r for r in rows if hit(r)]

    if sort == "ratio":
        rows.sort(key=lambda r: (r.get("ratio") is None, -(r.get("ratio") or 0)))
    elif sort == "score":
        rows.sort(key=lambda r: (-((r.get("sys_scores") or {}).get("2026") or 0),
                                 -(r.get("approved") or 0)))
    elif sort == "code":
        rows.sort(key=lambda r: r.get("code") or "")
    else:
        rows.sort(key=lambda r: (-(r.get("approved") or 0), r.get("code") or ""))

    items, meta = _paginate(rows, page, size)
    for it in items:
        ss = it.get("sys_scores") or {}
        it["prev_score"] = ss.get("2026")
        it["score_trend"] = [ss.get("2024"), ss.get("2025"), ss.get("2026")]
    systems = sorted({r.get("system") for r in (d.get("items") or []) if r.get("system")})
    return {"ok": True, "items": items, "count": len(rows), "systems": systems,
            "exam": d.get("exam"), "source": d.get("source"),
            "field_note": d.get("field_note"), "ratio_dist": d.get("ratio_dist"),
            "updated_at": d.get("updated_at"), **meta}


def fenbi_systems(q="", order="positions"):
    """系统级对照表：粉笔系统口径历年进面分 vs 本站按单位聚合的岗位进面分中位。

    两列来源不同、口径不同层（粉笔是「所属系统」，本站是「该系统下各单位的岗位」），
    差值只用来发现「谁明显不一致」，不能当成同一个数用。
    """
    d = _json_file(FENBI_BJ_PATH)
    if not d:
        return {"ok": False, "detail": "粉笔职位库未抓取"}
    rows = list(d.get("systems") or [])
    if q:
        k = q.strip().lower()
        rows = [r for r in rows if k in (r.get("system") or "").lower()]
    if order == "score":
        rows.sort(key=lambda r: -((r.get("fenbi_scores") or {}).get("2026") or 0))
    elif order == "diff":
        rows.sort(key=lambda r: -abs((r.get("gap") or {}).get("2026") or 0))
    elif order == "approved":
        rows.sort(key=lambda r: -(r.get("approved") or 0))
    return {"ok": True, "items": rows, "count": len(rows),
            "local_meta": d.get("local_meta"), "updated_at": d.get("updated_at")}


def fenbi_summary():
    """概览用的一小撮数字：职位数 / 招录 / 已过审 / 系统数 / 抓取时间。"""
    d = _json_file(FENBI_BJ_PATH)
    if not d:
        return {"ready": False}
    items = d.get("items") or []
    return {
        "ready": True,
        "exam": d.get("exam"),
        "count": d.get("count", len(items)),
        "headcount": sum(r.get("headcount") or 0 for r in items),
        "approved": sum(r.get("approved") or 0 for r in items),
        "system_count": d.get("system_count", 0),
        "department_count": d.get("department_count", 0),
        "ratio_dist": d.get("ratio_dist"),
        "updated_at": d.get("updated_at"),
        "fetched_at": (d.get("source") or {}).get("fetched_at"),
    }


def papers(year="", module=""):
    seen = {}
    for q in questions():
        if year and str(q.get("year")) != str(year):
            continue
        if module and q.get("module") != module:
            continue
        key = q.get("paper") or ""
        if key:
            seen[key] = seen.get(key, 0) + 1
    return [{"name": k, "count": v} for k, v in sorted(seen.items())]


def _filter_questions(module="", year="", region="", paper=""):
    rows = [q for q in questions() if q.get("usable", True)]
    if module:
        rows = [q for q in rows if q.get("module") == module]
    if year:
        rows = [q for q in rows if str(q.get("year")) == str(year)]
    if region:
        rows = [q for q in rows if q.get("region") == region]
    if paper:
        rows = [q for q in rows if q.get("paper") == paper]
    return rows


def pick_question(module="", year="", region="", paper="", exclude=""):
    rows = _filter_questions(module, year, region, paper)
    if not rows:
        return {"ok": False, "detail": "当前筛选下没有题目（先同步题库）"}
    st = state()
    done = {a.get("qid") for a in st["answers"]}
    fresh = [q for q in rows if q.get("id") not in done]
    pool = fresh or rows
    if exclude and len(pool) > 1:
        pool = [q for q in pool if q.get("id") != exclude] or pool
    q = random.choice(pool)
    return {"ok": True, "question": _public_question(q),
            "pool": {"total": len(rows), "unseen": len(fresh)}}


BANK_IMAGES_PATH = os.path.join(STUDY_DIR, "bank_images.json")
_bank_img_cache = {"mtime": None, "data": {}}


def _bank_images():
    """题库抓取时丢掉的图片链接：按题目 id 从 bank_images.json 补回来。"""
    try:
        mt = os.path.getmtime(BANK_IMAGES_PATH)
    except OSError:
        return {}
    if _bank_img_cache["mtime"] != mt:
        try:
            with open(BANK_IMAGES_PATH, encoding="utf-8") as f:
                _bank_img_cache["data"] = json.load(f) or {}
            _bank_img_cache["mtime"] = mt
        except (OSError, ValueError):
            return _bank_img_cache["data"]
    return _bank_img_cache["data"]


def _fill_images(q):
    """把题干里光秃秃的 [图片] 换成来源仓库里的真实图片链接。"""
    stem = q.get("stem") or ""
    if "[图片]" not in stem:
        return stem
    urls = _bank_images().get(q.get("id") or "") or []
    if not urls:
        return stem
    # 已经是 markdown 图片的（![图片](url)）别再填一遍，只补光秃秃的 [图片]
    parts = re.split(r"(?<!!)\[图片\]", stem)
    if len(parts) == 1:
        return stem
    out = [parts[0]]
    for i, part in enumerate(parts[1:]):
        if i < len(urls):
            out.append("![图片](%s)" % urls[i])
        else:
            out.append("[图片]")
        out.append(part)
    return "".join(out)


def _public_question(q):
    return {
        "id": q.get("id"), "module": q.get("module"), "year": q.get("year"),
        "region": q.get("region"), "paper": q.get("paper"),
        "knowledge": q.get("knowledge"), "stem": _fill_images(q),
        "material": q.get("material") or "",
        "options": q.get("options") or [], "source_url": q.get("source_url"),
    }


def _find_question(qid):
    for q in questions():
        if q.get("id") == qid:
            return q
    if (qid or "").startswith("mock:"):
        for raw in mock_papers():
            for q in raw["_questions"]:
                if q.get("id") == qid:
                    return q
    return None


def submit_answer(qid, choice, elapsed_ms=None):
    q = _find_question(qid)
    if not q:
        return {"ok": False, "detail": "题目不存在（可能题库已更新，请换一题）"}
    choice = (choice or "").strip().upper()[:1]
    correct = bool(choice) and choice == (q.get("answer") or "").upper()[:1]
    now = time.time()
    st = state()
    st["answers"].append({
        "qid": qid, "choice": choice, "correct": correct, "ts": now,
        "module": q.get("module"), "year": q.get("year"),
        "elapsed_ms": int(elapsed_ms) if elapsed_ms else None,
    })
    if not correct:
        w = st["wrong"].get(qid) or {"count": 0}
        w["count"] = w.get("count", 0) + 1
        w["last_choice"] = choice
        w["last_ts"] = now
        w["done"] = False
        w["module"] = q.get("module")
        w["year"] = q.get("year")
        st["wrong"][qid] = w
    else:
        w = st["wrong"].get(qid)
        if w:
            w["done"] = True
            w["done_ts"] = now
    _save_state(st)
    return {
        "ok": True, "correct": correct, "choice": choice,
        "answer": q.get("answer"), "explanation": q.get("explanation"),
        "knowledge": q.get("knowledge"), "today": _today_stats(st),
        "wrong_count": len([w for w in st["wrong"].values() if not w.get("done")]),
    }


def submit_answers(items):
    """批量记一次整卷作答（查看原值验证卷用）：判分规则与错题本口径跟 submit_answer 一致。

    items: [{"id": 题号, "choice": "A"}]；未作答（choice 为空）的题不写错题本。
    """
    st = state()
    now = time.time()
    by_id = {q.get("id"): q for q in questions()}
    recorded = correct_n = 0
    for it in items or []:
        it = it or {}
        qid = it.get("id")
        choice = (it.get("choice") or "").strip().upper()[:1]
        if not qid or not choice:
            continue
        q = by_id.get(qid) or _find_question(qid)
        if not q:
            continue
        correct = choice == (q.get("answer") or "").upper()[:1]
        st["answers"].append({
            "qid": qid, "choice": choice, "correct": correct, "ts": now,
            "module": q.get("module"), "year": q.get("year"),
            "elapsed_ms": None,
        })
        recorded += 1
        if correct:
            correct_n += 1
            w = st["wrong"].get(qid)
            if w:
                w["done"] = True
                w["done_ts"] = now
            continue
        w = st["wrong"].get(qid) or {"count": 0}
        w["count"] = w.get("count", 0) + 1
        w["last_choice"] = choice
        w["last_ts"] = now
        w["done"] = False
        w["module"] = q.get("module")
        w["year"] = q.get("year")
        st["wrong"][qid] = w
    if recorded:
        _save_state(st)
    return {"ok": True, "recorded": recorded, "correct": correct_n,
            "wrong": recorded - correct_n}


def wrong_list(module="", include_done=False):
    st = state()
    items = []
    for qid, w in st["wrong"].items():
        if not include_done and w.get("done"):
            continue
        if module and w.get("module") != module:
            continue
        q = _find_question(qid)
        if not q:
            continue
        items.append({
            "id": qid, "module": q.get("module"), "year": q.get("year"),
            "paper": q.get("paper"), "knowledge": q.get("knowledge"),
            "stem": _fill_images(q), "material": q.get("material") or "",
            "options": q.get("options"),
            "answer": q.get("answer"), "explanation": q.get("explanation"),
            "your_answer": w.get("last_choice"), "count": w.get("count", 0),
            "last_ts": time.strftime("%Y-%m-%d %H:%M", time.localtime(w.get("last_ts") or 0)),
            "done": bool(w.get("done")),
        })
    items.sort(key=lambda x: x.get("last_ts") or "", reverse=True)
    return {"ok": True, "items": items, "total": len(items)}


def remove_wrong(qid):
    st = state()
    if qid in st["wrong"]:
        st["wrong"].pop(qid)
        _save_state(st)
    return {"ok": True, "total": len([w for w in st["wrong"].values() if not w.get("done")])}


def reset_progress():
    st = state()
    st["answers"] = []
    st["wrong"] = {}
    _save_state(st)
    return {"ok": True}


# ---------------------------------------------------------------- 计划 / 统计

def get_plan():
    st = state()
    p = st["plan"]
    daily = int(p.get("daily_questions") or 20)
    today = _today_stats(st)
    days_left = None
    if p.get("exam_date"):
        try:
            import datetime
            d = datetime.date(*[int(x) for x in p["exam_date"].split("-")])
            days_left = (d - datetime.date.today()).days
        except (ValueError, TypeError):
            days_left = None
    return {"ok": True, "plan": p, "today": today, "daily": daily,
            "progress": min(100, round(today["answered"] * 100 / daily)) if daily else 0,
            "days_left": days_left}


def save_plan(payload):
    st = state()
    plan = st["plan"]
    if "daily_questions" in payload:
        try:
            plan["daily_questions"] = max(1, min(200, int(payload["daily_questions"])))
        except (ValueError, TypeError):
            pass
    if "exam_date" in payload:
        plan["exam_date"] = str(payload["exam_date"] or "")[:10]
    plan["updated_at"] = time.strftime("%Y-%m-%d %H:%M")
    _save_state(st)
    return get_plan()


def _today_stats(st=None):
    st = st or state()
    today = time.strftime("%Y-%m-%d")
    rows = [a for a in st["answers"]
            if time.strftime("%Y-%m-%d", time.localtime(a.get("ts") or 0)) == today]
    correct = sum(1 for a in rows if a.get("correct"))
    return {"answered": len(rows), "correct": correct,
            "accuracy": round(correct * 100 / len(rows)) if rows else 0}


def _day_key(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts or 0))


def stats(days=14):
    st = state()
    answers = st["answers"]
    correct = sum(1 for a in answers if a.get("correct"))
    today = _today_stats(st)

    # 连续学习天数：从今天（今天没答则从昨天）往前数
    day_set = {_day_key(a.get("ts")) for a in answers}
    streak = 0
    import datetime
    d = datetime.date.today()
    if str(d) not in day_set:
        d -= datetime.timedelta(days=1)
    while str(d) in day_set:
        streak += 1
        d -= datetime.timedelta(days=1)

    days = max(1, min(60, int(days or 14)))
    trend = []
    for i in range(days - 1, -1, -1):
        dd = datetime.date.today() - datetime.timedelta(days=i)
        key = str(dd)
        rows = [a for a in answers if _day_key(a.get("ts")) == key]
        trend.append({"date": key[5:], "answered": len(rows),
                      "correct": sum(1 for a in rows if a.get("correct"))})

    mod = {}
    for a in answers:
        m = a.get("module") or "未分类"
        s = mod.setdefault(m, {"module": m, "answered": 0, "correct": 0})
        s["answered"] += 1
        s["correct"] += 1 if a.get("correct") else 0
    module_stats = []
    for s in mod.values():
        s["accuracy"] = round(s["correct"] * 100 / s["answered"]) if s["answered"] else 0
        module_stats.append(s)
    module_stats.sort(key=lambda x: (_module_rank(x["module"]), x["module"]))
    weak = sorted([s for s in module_stats if s["answered"] >= 3], key=lambda x: x["accuracy"])[:2]

    wrong_open = len([w for w in st["wrong"].values() if not w.get("done")])
    return {
        "ok": True,
        "total": {"answered": len(answers), "correct": correct,
                  "accuracy": round(correct * 100 / len(answers)) if answers else 0},
        "today": today, "streak": streak, "trend": trend,
        "modules": module_stats, "weak": weak, "wrong": wrong_open,
        "reads": len(st["reads"]),
    }


def status():
    mats = materials()
    qs = questions()
    st = state()
    meta = {}
    try:
        with open(META_PATH, encoding="utf-8") as f:
            meta = json.load(f)
    except (OSError, ValueError):
        pass
    mocks = [_mock_brief(m) for m in mock_papers()]
    sl = scorelines()
    return {
        "ok": True,
        "materials": {"total": len(mats), "categories": categories()},
        "questions": {"total": len(qs), "usable": sum(1 for q in qs if q.get("usable", True)),
                      "modules": modules(), "years": years(),
                      "regions": regions()},
        "mocks": {"total": len(mocks), "latest": mocks[0] if mocks else None},
        "scorelines": {"ready": sl.get("ok", False), "region": sl.get("region"),
                       "count": sl.get("count", 0),
                       "latest_year": (sl.get("years") or [{}])[0].get("year") if sl.get("years") else None},
        "today": _today_stats(st),
        "wrong": len([w for w in st["wrong"].values() if not w.get("done")]),
        "reads": len(st["reads"]),
        "sync": {"meta": meta, "task": sync_status()},
    }


# ---------------------------------------------------------------- 同步任务

def _tail(path, n=14):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        return [x.rstrip() for x in lines[-n:]]
    except OSError:
        return []


def sync_status():
    out = dict(SYNC)
    out["log"] = _tail(LOG_PATH)
    out["meta"] = {}
    try:
        with open(META_PATH, encoding="utf-8") as f:
            out["meta"] = json.load(f)
    except (OSError, ValueError):
        pass
    return out


def start_sync(fenbi_pages=1, gwy_years="2026", categories="12,178,181,177,164", modules=""):
    with _lock:
        if SYNC["running"]:
            return {"ok": False, "detail": "已有同步任务在跑，请稍候"}
        script = os.path.join(BASE, "tools", "sync_study.py")
        cmd = [sys.executable, script,
               "--fenbi-pages", str(max(1, min(20, int(fenbi_pages or 2)))),
               "--fenbi-categories", str(categories or "12,178,181"),
               "--gwy-years", str(gwy_years or "2026")]
        if modules:
            cmd += ["--gwy-modules", str(modules)]
        os.makedirs(STUDY_DIR, exist_ok=True)
        SYNC.update({"running": True, "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                     "finished_at": "", "exit_code": None, "args": " ".join(cmd[2:])})
        log = open(LOG_PATH, "w", encoding="utf-8")
        try:
            proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT,
                                    cwd=ROOT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:                                    # noqa: BLE001
            log.close()
            SYNC.update({"running": False, "finished_at": time.strftime("%Y-%m-%d %H:%M:%S")})
            return {"ok": False, "detail": "启动同步失败：%s" % e}

        def wait():
            code = proc.wait()
            log.close()
            SYNC.update({"running": False, "exit_code": code,
                         "finished_at": time.strftime("%Y-%m-%d %H:%M:%S")})
            _cache["materials"] = (None, [])
            _cache["questions"] = (None, [])

        threading.Thread(target=wait, daemon=True).start()
        return {"ok": True, "task": sync_status()}
