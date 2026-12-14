# -*- coding: utf-8 -*-
"""申论模块数据层：素材库（评论文章）/ 真题 / 金句 / 题型方法 / 作答批改。

- 只读 tools/sync_shenlun.py 产出的 essays.jsonl / questions.jsonl / papers.json
- 作答稿与收藏写 data/gongkao/shenlun/drafts.json（本地，不外发）
- 批改走工作台 LLM 收口（data/setting/llm.json → apps.gongkao），复用 article_writer._chat
"""
import json
import os
import random
import re
import subprocess
import sys
import threading
import time
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))          # system/gongkao
ROOT = os.path.dirname(os.path.dirname(BASE))              # gongzuotai
SL_DIR = os.path.join(ROOT, "data", "gongkao", "shenlun")
ESSAYS_PATH = os.path.join(SL_DIR, "essays.jsonl")
QUESTIONS_PATH = os.path.join(SL_DIR, "questions.jsonl")
PAPERS_PATH = os.path.join(SL_DIR, "papers.json")
META_PATH = os.path.join(SL_DIR, "sync_meta.json")
DRAFTS_PATH = os.path.join(SL_DIR, "drafts.json")
LOG_PATH = os.path.join(SL_DIR, "sync.log")
SYNC_SCRIPT = os.path.join(BASE, "tools", "sync_shenlun.py")

_lock = threading.RLock()
_cache = {"essays": (None, []), "questions": (None, []), "papers": (None, {}),
          "drafts": (None, {})}

SYNC = {"running": False, "started_at": "", "finished_at": "",
        "exit_code": None, "args": ""}

# ---------------------------------------------------------------- 读盘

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
    cmt, rows = _cache[kind]
    if mt is not None and cmt == mt:
        return rows
    rows = _read_jsonl(path)
    _cache[kind] = (mt, rows)
    return rows


def essays():
    return _rows("essays", ESSAYS_PATH)


def questions():
    return _rows("questions", QUESTIONS_PATH)


def papers():
    mt = _mtime(PAPERS_PATH)
    cmt, obj = _cache["papers"]
    if mt is not None and cmt == mt:
        return obj
    obj = {}
    if os.path.isfile(PAPERS_PATH):
        try:
            with open(PAPERS_PATH, encoding="utf-8") as f:
                obj = json.load(f) or {}
        except ValueError:
            obj = {}
    _cache["papers"] = (mt, obj)
    return obj


def _meta():
    if os.path.isfile(META_PATH):
        try:
            with open(META_PATH, encoding="utf-8") as f:
                return json.load(f) or {}
        except ValueError:
            return {}
    return {}


def _drafts():
    mt = _mtime(DRAFTS_PATH)
    cmt, obj = _cache["drafts"]
    if mt is not None and cmt == mt:
        return obj
    obj = {}
    if os.path.isfile(DRAFTS_PATH):
        try:
            with open(DRAFTS_PATH, encoding="utf-8") as f:
                obj = json.load(f) or {}
        except ValueError:
            obj = {}
    _cache["drafts"] = (mt, obj)
    return obj


def _save_drafts(obj):
    os.makedirs(SL_DIR, exist_ok=True)
    tmp = DRAFTS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, DRAFTS_PATH)
    _cache["drafts"] = (_mtime(DRAFTS_PATH), obj)


def _brief_essay(m):
    return {k: m.get(k) for k in
            ("id", "source", "column", "prefix", "title", "date", "url",
             "chars", "themes", "page")}


def _today():
    return datetime.now().strftime("%Y-%m-%d")


# ---------------------------------------------------------------- 状态 / 统计

def status():
    es = essays()
    ps = papers().get("papers") or []
    qs = questions()
    by_source, by_column = {}, {}
    for e in es:
        by_source[e.get("source") or "其他"] = by_source.get(e.get("source") or "其他", 0) + 1
        if e.get("source") == "人民日报":
            c = e.get("column") or "评论"
            by_column[c] = by_column.get(c, 0) + 1
    by_year = {}
    for p in ps:
        y = str(p.get("year") or "—")
        by_year[y] = by_year.get(y, 0) + 1
    by_type = {}
    for q in qs:
        t = q.get("type") or "其他"
        by_type[t] = by_type.get(t, 0) + 1
    latest_date = max([e.get("date") or "" for e in es], default="")
    return {
        "ok": True,
        "essays": {"total": len(es), "by_source": by_source, "by_column": by_column,
                   "latest_date": latest_date},
        "papers": {"total": len(ps), "by_year": by_year},
        "questions": {"total": len(qs), "by_type": by_type},
        "drafts": len(_drafts()),
        "sync": dict(_meta(), **{"running": SYNC["running"]}),
    }


def themes():
    cnt = {}
    for e in essays():
        for t in (e.get("themes") or []):
            cnt[t] = cnt.get(t, 0) + 1
    rows = [{"name": k, "count": v} for k, v in cnt.items()]
    rows.sort(key=lambda x: -x["count"])
    return {"ok": True, "items": rows}


# ---------------------------------------------------------------- 素材

THEME_ORDER = None


def list_essays(source="", column="", theme="", q="", page=1, size=20):
    rows = essays()
    if source:
        rows = [r for r in rows if (r.get("source") or "") == source]
    if column:
        rows = [r for r in rows if (r.get("column") or "") == column]
    if theme:
        rows = [r for r in rows if theme in (r.get("themes") or [])]
    if q:
        kw = q.strip()
        if kw:
            def hit(r):
                if kw in (r.get("title") or ""):
                    return True
                return any(kw in p for p in (r.get("paragraphs") or []))
            rows = [r for r in rows if hit(r)]
    rows = sorted(rows, key=lambda r: (r.get("date") or "", r.get("id") or ""), reverse=True)
    try:
        page = max(1, int(page))
        size = min(100, max(5, int(size)))
    except (TypeError, ValueError):
        page, size = 1, 20
    total = len(rows)
    pages = (total + size - 1) // size or 1
    start = (page - 1) * size
    return {"ok": True, "items": [_brief_essay(r) for r in rows[start:start + size]],
            "total": total, "page": page, "size": size, "pages": pages}


def get_essay(eid):
    rows = essays()
    idx = None
    for i, r in enumerate(rows):
        if r.get("id") == eid:
            idx = i
            break
    if idx is None:
        return {"ok": False, "detail": "没有这篇文章（可能尚未同步）"}
    cur = rows[idx]

    def nb(step):
        j = idx + step
        while 0 <= j < len(rows):
            if rows[j].get("source") == cur.get("source"):
                return _brief_essay(rows[j])
            j += step
        return None

    same_theme = []
    for r in rows:
        if r.get("id") == eid:
            continue
        if set(r.get("themes") or []) & set(cur.get("themes") or []):
            same_theme.append(_brief_essay(r))
        if len(same_theme) >= 6:
            break
    return {"ok": True, "essay": cur, "prev": nb(-1), "next": nb(1),
            "related": same_theme}


def quote_list(theme="", page=1, size=30):
    items = []
    for e in essays():
        if theme and theme not in (e.get("themes") or []):
            continue
        for q in (e.get("quotes") or []):
            items.append({"text": q, "essay_id": e.get("id"), "title": e.get("title"),
                          "source": e.get("source"), "column": e.get("column"),
                          "date": e.get("date"), "themes": e.get("themes") or []})
    items.sort(key=lambda x: x.get("date") or "", reverse=True)
    try:
        page = max(1, int(page))
        size = min(100, max(10, int(size)))
    except (TypeError, ValueError):
        page, size = 1, 30
    total = len(items)
    start = (page - 1) * size
    return {"ok": True, "items": items[start:start + size], "total": total,
            "page": page, "size": size, "pages": (total + size - 1) // size or 1}


# ---------------------------------------------------------------- 真题

def list_papers(year="", area="", q=""):
    ps = (papers().get("papers") or [])
    if year:
        ps = [p for p in ps if str(p.get("year") or "") == str(year)]
    if area:
        ps = [p for p in ps if (p.get("area") or "") == area]
    if q:
        kw = q.strip()
        ps = [p for p in ps if kw in (p.get("title") or "") or kw in (p.get("paper_type") or "")]
    ps = sorted(ps, key=lambda p: (-(p.get("year") or 0), p.get("area") or "",
                                   p.get("paper_type") or ""))
    areas, years = {}, {}
    for p in (papers().get("papers") or []):
        areas[p.get("area") or "—"] = areas.get(p.get("area") or "—", 0) + 1
        years[str(p.get("year") or "—")] = years.get(str(p.get("year") or "—"), 0) + 1
    return {"ok": True, "items": ps, "total": len(ps),
            "areas": sorted([{"name": k, "count": v} for k, v in areas.items()],
                            key=lambda x: -x["count"]),
            "years": sorted([{"name": k, "count": v} for k, v in years.items()],
                            key=lambda x: x["name"], reverse=True)}


def get_paper(pid):
    ps = papers().get("papers") or []
    p = next((x for x in ps if x.get("id") == pid), None)
    if not p:
        return {"ok": False, "detail": "没有这套卷（可能尚未同步）"}
    qs = [q for q in questions() if q.get("paper_id") == pid]
    qs.sort(key=lambda q: q.get("no") or 0)
    brief = [{"id": q.get("id"), "no": q.get("no"), "type": q.get("type"),
              "stem": q.get("stem"), "requirement": q.get("requirement"),
              "material_nos": q.get("material_nos") or [],
              "has_answer": bool(q.get("answer")), "chars": q.get("chars")} for q in qs]
    return {"ok": True, "paper": p, "questions": brief}


def get_question(qid, with_answer=1):
    q = next((x for x in questions() if x.get("id") == qid), None)
    if not q:
        return {"ok": False, "detail": "没有这道题"}
    out = dict(q)
    if not with_answer:
        out.pop("answer", None)
        out.pop("answer_note", None)
    out["draft"] = (_drafts().get(qid) or {}).get("text", "")
    return {"ok": True, "question": out}


def pick_question(qtype="", year="", area="", exclude=""):
    rows = questions()
    if qtype:
        rows = [q for q in rows if (q.get("type") or "") == qtype]
    if year:
        rows = [q for q in rows if str(q.get("year") or "") == str(year)]
    if area:
        rows = [q for q in rows if (q.get("area") or "") == area]
    rows = [q for q in rows if q.get("stem") and q.get("id") != exclude]
    if not rows:
        return {"ok": False, "detail": "当前筛选下没有题目，换个题型或年份试试"}
    q = random.choice(rows)
    out = dict(q)
    out.pop("answer", None)
    out.pop("answer_note", None)
    return {"ok": True, "question": out, "pool": len(rows)}


# ---------------------------------------------------------------- 作答稿

def save_draft(body):
    body = body or {}
    qid = (body.get("id") or "").strip()
    text = body.get("text")
    if not qid:
        return {"ok": False, "detail": "缺少题目 id"}
    if text is None:
        return {"ok": False, "detail": "缺少作答内容"}
    with _lock:
        obj = dict(_drafts())
        rec = {"text": text, "chars": len(re.sub(r"\s", "", text)),
               "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M")}
        if not text.strip():
            obj.pop(qid, None)
        else:
            obj[qid] = rec
        _save_drafts(obj)
    return {"ok": True, "draft": rec if text.strip() else None, "total": len(obj)}


def list_drafts():
    obj = _drafts()
    qmap = {q.get("id"): q for q in questions()}
    items = []
    for qid, rec in obj.items():
        q = qmap.get(qid) or {}
        items.append({"id": qid, "title": q.get("paper_title"), "no": q.get("no"),
                      "type": q.get("type"), "stem": q.get("stem"),
                      "chars": rec.get("chars"), "updated_at": rec.get("updated_at")})
    items.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
    return {"ok": True, "items": items, "total": len(items)}


# ---------------------------------------------------------------- 批改（LLM）

REVIEW_MAX = 4000


def _trim(s, n):
    s = s or ""
    return s if len(s) <= n else s[:n] + "……（已截断）"


def review(body):
    body = body or {}
    qid = (body.get("id") or "").strip()
    text = (body.get("text") or "").strip()
    if not qid:
        return {"ok": False, "detail": "缺少题目 id"}
    if len(text) < 20:
        return {"ok": False, "detail": "作答太短（少于 20 字），先写点内容再批改"}
    q = next((x for x in questions() if x.get("id") == qid), None)
    if not q:
        return {"ok": False, "detail": "没有这道题"}

    try:
        import article_writer as AW
    except Exception as e:                                        # noqa: BLE001
        return {"ok": False, "detail": "模型模块不可用：%s" % e}

    prompt = (
        "你是公务员考试申论阅卷老师。请按题目要求批改下面这份考生作答。\n\n"
        "【题目】\n%s\n\n"
        "【作答要求】\n%s\n\n"
        "【给定材料（节选）】\n%s\n\n"
        "【参考答案（公开题库整理，非官方，仅作采分点参照）】\n%s\n\n"
        "【考生作答】\n%s\n\n"
        "请严格按下面的结构输出，用 Markdown，不要写多余寒暄：\n"
        "## 估分\n给出得分区间（若题目给了分值，按该分值折算），并用一句话说明依据。\n"
        "## 采分点命中\n逐条列：要点 → 命中/部分命中/未命中 → 考生原文依据（引用原话，不要改写）。\n"
        "## 主要问题\n最多 3 条，按扣分影响排序，每条指出具体到句子的毛病（要点缺失/条理混乱/表述口语/超字数/格式错）。\n"
        "## 修改建议\n给出能直接套用的改法：补哪个要点、怎么分条、哪些词换成规范表达。必要时给出改写示例。\n"
        "## 总评\n一两句话。\n\n"
        "硬性要求：不得编造材料里没有的内容；参考答案不是标准答案，"
        "若考生答案与参考答案不同但同样成立，必须明确认可并说明理由。"
    ) % (_trim(q.get("stem"), 1200), _trim(q.get("requirement"), 400),
         _trim(q.get("materials"), REVIEW_MAX), _trim(q.get("answer"), 2500),
         _trim(text, REVIEW_MAX))

    t0 = time.time()
    try:
        md, provider, model = AW._chat(
            [{"role": "user", "content": prompt}], 2600, temperature=0.25)
    except Exception as e:                                        # noqa: BLE001
        return {"ok": False, "detail": "批改失败：%s" % str(e)[:300]}
    return {"ok": True, "review": md, "provider": provider, "model": model,
            "elapsed": round(time.time() - t0, 1), "chars": len(text)}


# ---------------------------------------------------------------- 题型方法库

TYPES = [
    {
        "key": "归纳概括",
        "name": "归纳概括",
        "alias": "单一题 · 最基础也最容易丢分",
        "full": "10–20 分",
        "points": [
            "审题先定「要素」：问的是问题、原因、影响、做法，还是特点/变化？要素定错，全盘皆输。",
            "找点靠材料，不靠脑补：一段一段划关键词，材料里的原词优先于自己的概括。",
            "分类合并：同义项归堆，按「主体/层面/时间」搭 3–5 条骨架，条与条之间不交叉。",
            "书写：总括句 + 分条（一、二、三…），每条「小标题 + 具体表现」，控制在字数上限的 85%。",
        ],
        "traps": [
            "把「概括」写成「分析」——加了材料里没有的推论。",
            "要点全塞一段，阅卷人扫不到。",
            "抄原句整段，超出字数被截断，后面的分点全丢。",
        ],
        "template": "问题主要表现为：\n一、××方面。……\n二、××方面。……\n三、××方面。……",
    },
    {
        "key": "综合分析",
        "name": "综合分析",
        "alias": "解释 / 评价 / 启示 三类",
        "full": "15–20 分",
        "points": [
            "解释型（谈谈对某句话的理解）：释义 → 拆解（为什么这么说）→ 结论。开头必须先把这句话翻译成大白话。",
            "评价型（对某观点/现象的看法）：表态 → 分析合理之处 → 分析不足 → 收尾提对策或补充。",
            "启示型（某人某地的做法带来什么启示）：提炼做法 → 上升到一般性经验 → 落到「怎么办」。",
            "总—分—总结构最稳；分析部分按「是什么—为什么—怎么办」或「利—弊—对策」展开。",
        ],
        "traps": [
            "只解释不分析，写成了名词解释。",
            "评价题只写一边（全好或全坏），漏掉辩证。",
            "把启示写成对策清单，丢了「从中得出什么道理」。",
        ],
        "template": "这句话的意思是……（释义）。\n其合理性在于……；但其局限在于……\n因此，应当……",
    },
    {
        "key": "提出对策",
        "name": "提出对策",
        "alias": "问题导向 · 要求可执行",
        "full": "15–25 分",
        "points": [
            "先定问题：对策必须对着材料里的问题来，问题没提过的领域不要凭空发挥。",
            "每条对策写全五要素之一二即可：主体（谁来干）+ 手段（怎么干）+ 内容（干什么）+ 目的（为了什么）。",
            "来源优先级：材料里的直接经验 > 材料里专家/群众的建议 > 通用知识（宣传、监管、投入、考核、法治）。",
            "分条成段，一条一个动宾短语开头（健全……／完善……／强化……），不要写成流水句。",
        ],
        "traps": [
            "只有口号没有动作（「加强重视」不算对策）。",
            "对策与问题不对应，答非所问。",
            "同一条里塞三件事，阅卷人按一条给分，白写。",
        ],
        "template": "一、健全××机制。由××牵头，建立××制度，明确××，解决××问题。\n二、强化××保障。……",
    },
    {
        "key": "贯彻执行",
        "name": "贯彻执行（公文）",
        "alias": "格式分最容易拿 · 文种多但套路固定",
        "full": "15–25 分",
        "points": [
            "格式四件套：标题 + 称谓 + 正文 + 落款（日期）。题目说「提纲」可省落款，说「讲话稿」必须有称谓。",
            "标题写法：发文机关 + 事由 + 文种，或直接用「关于××的××」。",
            "正文按「发文缘由—具体事项—结语」三段；讲话稿要有开场问候与号召结尾。",
            "身份意识：题目给的身份（如「你是郭队长」）决定语气与权限，别写出越权的承诺。",
        ],
        "traps": [
            "漏标题或漏落款，格式分直接没了。",
            "写成申论小作文，不分条不列点。",
            "通篇「我认为」，忘了自己代表单位。",
        ],
        "template": "关于××的××（提纲）\n\n一、基本情况\n二、主要做法\n三、存在问题\n四、下一步打算",
        "kinds": [
            ["讲话稿/发言稿", "称谓 + 开场（背景/感受）+ 主体分条 + 号召结尾。口语化但不随意。"],
            ["倡议书", "标题 + 称谓 + 背景与意义 + 倡议内容（分条、可用「一是…二是…」）+ 呼吁 + 落款。"],
            ["汇报提纲", "基本情况 + 主要做法 + 成效 + 问题 + 下一步。只写要点，不写长句。"],
            ["工作方案", "指导思想 + 工作目标 + 主要任务（分条带责任主体）+ 保障措施 + 时间安排。"],
            ["公开信/回信", "称谓 + 关切回应 + 具体说明 + 态度承诺 + 落款。"],
            ["编者按/短评", "200–400 字，一段式或两三段：由头 + 观点 + 号召，语言凝练有锋芒。"],
            ["调研报告", "调研背景与方法 + 现状（成绩与问题） + 原因分析 + 对策建议。"],
            ["宣传稿/新闻稿", "导语（5W）+ 主体（做法与成效）+ 结尾（意义或展望）。"],
        ],
    },
    {
        "key": "文章写作",
        "name": "文章写作（大作文）",
        "alias": "决定上岸的一道题 · 立意定生死",
        "full": "35–40 分",
        "points": [
            "立意：从材料里抽一个能覆盖全篇的观点，切忌只抓一个细枝末节。标题即立意，别写空泛的「论××」。",
            "结构：总—分—总。开头三句（背景/现象 → 问题 → 亮出总论点），三个分论点成段，结尾回扣升华。",
            "分论点：并列或递进，每段「分论点句 + 道理（2–3 句）+ 事例（1 个，材料内优先）+ 回扣」。",
            "语言：多用四字短语与对偶句式，少用「我觉得」「大家都知道」；引用规范表述（政策话语）比堆名言管用。",
        ],
        "traps": [
            "脱离材料自说自话，判为跑题。",
            "三个分论点互相包含，等于只写了一个。",
            "通篇举例无说理，像素材堆砌。",
            "标题喊口号，正文无对应。",
        ],
        "template": "标题：以××之笔 绘××新篇\n\n开头：现象/背景（2 句）+ 问题（1 句）+ 总论点（1 句）\n\n分论点一：××是××的前提。……\n分论点二：××是××的关键。……\n分论点三：××是××的保障。……\n\n结尾：回扣总论点 + 升华到时代/人民",
    },
]

EXPRESSIONS = [
    ("动宾搭配", ["健全机制", "压实责任", "补齐短板", "畅通渠道", "凝聚共识", "激发活力",
                  "兜牢底线", "优化供给", "强化监管", "靶向施策", "久久为功", "精准滴灌"]),
    ("问题表述", ["供给不足与需求错配并存", "重形式轻实效", "部门之间信息壁垒尚未打破",
                  "基层承接能力与事权不匹配", "政策落地存在「最后一公里」梗阻"]),
    ("意义表述", ["既是……的现实需要，也是……的必然要求", "为……提供了根本遵循",
                  "把……的制度优势转化为治理效能", "让发展成果更多更公平惠及全体人民"]),
    ("对策表述", ["以……为抓手，推动……", "坚持问题导向，聚焦……精准发力",
                  "构建「政府主导、社会协同、公众参与」的……格局",
                  "建立……的动态调整与评估机制"]),
]


def types():
    return {"ok": True, "items": TYPES, "expressions": EXPRESSIONS,
            "note": "方法框架为公开考试通用方法论整理，不等同于官方评分标准；"
                    "真题参考答案均为公开题库整理版本，非官方答案。"}


# ---------------------------------------------------------------- 同步任务

def sync_status():
    tail = ""
    if os.path.isfile(LOG_PATH):
        try:
            with open(LOG_PATH, encoding="utf-8", errors="replace") as f:
                tail = "".join(f.readlines()[-12:])
        except OSError:
            tail = ""
    return {"running": SYNC["running"], "started_at": SYNC["started_at"],
            "finished_at": SYNC["finished_at"], "exit_code": SYNC["exit_code"],
            "args": SYNC["args"], "log": tail}


def start_sync(essay_days=15, papers_years="2023,2024,2025,2026", skip_essays=False,
               skip_papers=False):
    if SYNC["running"]:
        return {"ok": True, "task": sync_status(), "detail": "同步已在进行中"}
    cmd = [sys.executable, SYNC_SCRIPT, "--essay-days", str(essay_days),
           "--papers-years", papers_years]
    if skip_essays:
        cmd.append("--skip-essays")
    if skip_papers:
        cmd.append("--skip-papers")
    os.makedirs(SL_DIR, exist_ok=True)
    logf = open(LOG_PATH, "w", encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env.pop(k, None)
    try:
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=logf, stderr=subprocess.STDOUT,
                                env=env, creationflags=0x08000000)
    except Exception as e:                                        # noqa: BLE001
        return {"ok": False, "detail": "启动同步失败：%s" % e}

    SYNC.update({"running": True, "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 "finished_at": "", "exit_code": None,
                 "args": " ".join(cmd[2:])})

    def wait():
        code = proc.wait()
        logf.close()
        SYNC["running"] = False
        SYNC["exit_code"] = code
        SYNC["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _cache["essays"] = (None, [])
        _cache["questions"] = (None, [])
        _cache["papers"] = (None, {})

    threading.Thread(target=wait, daemon=True).start()
    return {"ok": True, "task": sync_status()}
