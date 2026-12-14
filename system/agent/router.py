# -*- coding: utf-8 -*-
"""域路由 + 规则回答 + 可选 LLM 润色。

意图识别模型优先（domain + action），模型不可用或输出不合法时回退关键词规则；
取数仍是确定性模板，模型只负责把结论说顺，避免 Agent 在没有审批的情况下「自由发挥」。
"""
import json
import re
import time
from datetime import date, datetime, timedelta

import llm
import skills as skills_mod
import store
import tools

DOMAINS = [
    ("crossborder", ["跨境", "香港", "身份", "永居", "银行卡", "开户", "汇丰", "中银",
                     "esim", "sim", "代理", "出口ip", "签证", "续签", "海外配置", "离岸",
                     "境外", "海外资产"]),
    ("health", ["健康", "体重", "睡眠", "运动", "血压", "血糖", "bmi", "心率", "步数",
                "饮水", "喝水", "身体", "减肥", "减脂", "体检", "锻炼", "体脂", "失眠",
                "腰酸", "疲惫", "精力", "饮食", "早餐"]),
    ("wealth", ["资产", "净值", "净资产", "负债", "投资", "现金", "存款", "房产", "财富",
                "配置", "风险", "仓位", "收益", "收入", "支出", "结余", "应急", "信用卡",
                "欠款", "市值", "加仓", "基金", "股票", "通胀", "房贷", "开销", "预算"]),
    ("career", ["职业", "招聘", "职位", "简历", "面试", "求职", "岗位",
                "工作机会", "跳槽", "转行", "秋招", "春招", "找工作", "薪资"]),
    ("todo", ["待办", "任务", "逾期", "打卡", "今天做", "今天要", "完成情况", "清单",
              "目标", "日程", "到期", "优先处理"]),
    ("info", ["新闻", "资讯", "信息", "情报", "热榜", "热搜", "新闻联播", "宏观",
              "政策", "舆情", "值得看", "采集", "热点", "国际新闻", "社会新闻",
              "科技新闻"]),
    ("apps", ["应用", "服务", "端口", "进程", "启动", "离线", "运行状态", "工作台",
              "数据中枢", "调度中心", "在线率", "重启"]),
]
DOMAIN_METRICS = {
    "health": ["health.daily", "health.records"],
    "wealth": ["wealth.net_worth", "wealth.risk_state", "wealth.portfolio"],
    "career": ["career.stats", "career.items"],
    "todo": ["todo.today"],
    "info": ["info.pipeline", "info.digest", "info.hotlist"],
    "crossborder": ["crossborder.cases", "crossborder.network"],
    "apps": ["apps.status"],
    "general": ["todo.today", "health.daily", "wealth.net_worth", "info.digest",
                "info.pipeline"],
}
DOMAIN_NAME = {"health": "健康", "wealth": "财富", "career": "职业", "todo": "待办",
               "info": "信息", "crossborder": "跨境", "apps": "应用",
               "general": "综合"}
DOMAIN_KEYS = tuple(DOMAIN_NAME)
ACTION_KEYS = ("read", "write", "chat")

WRITE_WORDS = ("创建待办", "建个待办", "加个待办", "新增待办", "记个待办",
               "新建任务", "提醒我", "帮我记", "添加任务", "新建待办",
               "创建任务", "添加待办", "加个任务", "加到待办", "加入待办",
               "记一下", "记下来", "提醒一下", "设置提醒")
# 「把 X 加到待办」标题在动词前，「加入待办：X」标题在动词后
_PREFIX_WRITE_WORDS = {"加到待办"}
DUE_WORDS = {"今天": 0, "明天": 1, "后天": 2}

# ---------------------------------------------------------------- 意图识别
# 模型优先：让模型在固定枚举里选领域与动作，规则只在模型不可用/输出不合法时兜底。
# 缓存命中避免同一句话（重试、刷新、评测重复跑）反复消耗模型。
_INTENT_CACHE = {}
_INTENT_CACHE_TTL = 600
_INTENT_CACHE_MAX = 512

INTENT_SYSTEM = """你是「个人工作台」个人智能体的意图分类器。只输出一个 JSON 对象，不要 markdown 代码块，不要解释。

领域枚举（必须选一个）：
- health 健康：体重、睡眠、运动、饮食、体检、血压、心率、步数、饮水、减肥、身体状况
- wealth 财富：资产、净资产、负债、存款、现金、投资、理财、仓位、收益、房产、财务风险
- career 职业：求职、职位、招聘、简历、面试、岗位、跳槽、转行、秋招、职业规划、工作机会
- todo 待办：待办、任务、提醒、打卡、日程、清单、目标进度、逾期
- info 信息：新闻、资讯、热点、热榜、热搜、新闻联播、情报、舆情、政策、宏观
- crossborder 跨境：香港身份、永居、签证、续签、境外开户、银行卡、离岸、海外配置、eSIM、出口IP、跨境材料清单
- apps 应用：工作台自身应用/服务的状态、端口、进程、启动、离线、运行情况
- general 综合：问候、闲聊、自我介绍、问能力边界，或无法归入以上

动作枚举（必须选一个）：
- read 提问、查询、分析、总结、给建议、咨询求助（话题再泛也算 read）
- write 明确要求把这件事实体记录下来（新增、记录、创建待办/任务/提醒/日程）
- chat 只有问候近况（如「你好」「今天过得怎么样」）、寒暄、感谢、告别、
  问「你是谁/能做什么」，且没有具体数据请求

判断要点：
1. 只要是「创建/记录待办、任务、提醒、日程」，domain 一律 todo，不论内容属于哪个领域
   （「创建待办：准备面试材料」→ todo；「提醒我9点吃药」→ todo）。
2. 其余情况先看用户最终想处理的事，不要被顺带提到的词带偏；多个领域时选最想处理的那个。
3. 「提醒我」「记一下」「设置提醒」「加到待办」属于 write；问「今天有什么待办」属于 read。
4. 只是在问方案、问某目标是否可行（如「降到 90 分钟可以吗」）属于 read，不要用 write。
5. 跨境身份/开户/签证/材料清单类即便问的是流程，也归 crossborder，不要归 general。
6. 「该做什么/该关注什么/先做什么/怎么办/该不该/有什么建议」都是 read，不是 chat；
   不确定时给 general，confidence 低于 0.6。

输出格式：
{"domain":"health|wealth|career|todo|info|crossborder|apps|general","action":"read|write|chat","confidence":0.0,"reason":"不超过20字"}"""

_DOMAIN_ALIASES = {
    "finance": "wealth", "money": "wealth", "asset": "wealth", "assets": "wealth",
    "job": "career", "work": "career", "task": "todo", "tasks": "todo",
    "reminder": "todo", "news": "info", "system": "apps", "app": "apps",
    "border": "crossborder", "cross-border": "crossborder", "immigration": "crossborder",
    "health": "health", "wealth": "wealth", "career": "career", "todo": "todo",
    "info": "info", "apps": "apps", "general": "general", "other": "general",
}
_ACTION_ALIASES = {"query": "read", "ask": "read", "analysis": "read",
                   "create": "write", "add": "write", "todo": "write",
                   "smalltalk": "chat", "greeting": "chat", "none": "chat"}
_CHAT_WORDS = ("你好", "早上好", "晚上好", "在吗", "谢谢", "辛苦了", "晚安",
               "你是谁", "你能做什么", "介绍一下你自己", "今天过得怎么样")


def _chat_rule(text):
    """规则兜底也要能认出寒暄，否则模型挂掉时「在吗」会被当成数据查询。"""
    low = re.sub(r"[\s，。！？!?,.~～]+", "", str(text or ""))
    return 0 < len(low) <= 16 and any(w in low for w in _CHAT_WORDS)


def classify_rules(text):
    low = str(text or "").lower()
    for domain, words in DOMAINS:
        for w in words:
            if w.lower() in low:
                return domain
    # 没命中领域词但明确是要记待办/提醒：归 todo，而不是 general
    return "todo" if write_intent(text) else "general"


def _intent_from_json(raw):
    """从模型输出里抠出 JSON；字段不合法就返回 None 交给规则兜底。"""
    s = str(raw or "").strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.I)
    m = re.search(r"\{.*", s, re.S)
    if not m:
        return None
    body = m.group(0).strip()
    obj = {}
    try:
        parsed = json.loads(body)
        if isinstance(parsed, dict):
            obj = parsed
    except ValueError:
        # 输出被 max_tokens 截断时 JSON 不闭合；domain/action 仍可用正则取
        for key in ("domain", "action"):
            mm = re.search(r'"%s"\s*:\s*"([^"]+)"' % key, body)
            if mm:
                obj[key] = mm.group(1)
        mm = re.search(r'"confidence"\s*:\s*([0-9.]+)', body)
        if mm:
            obj["confidence"] = mm.group(1)
    if not obj:
        return None
    domain = str(obj.get("domain") or "").strip().lower()
    action = str(obj.get("action") or "").strip().lower()
    domain = _DOMAIN_ALIASES.get(domain, domain)
    action = _ACTION_ALIASES.get(action, action)
    if domain not in DOMAIN_KEYS:
        return None
    if action not in ACTION_KEYS:
        action = "read"
    try:
        confidence = max(0.0, min(1.0, float(obj.get("confidence"))))
    except (TypeError, ValueError):
        confidence = 0.6
    return {"domain": domain, "action": action, "confidence": confidence,
            "reason": str(obj.get("reason") or "")[:40]}


def classify_ex(text, use_llm=True):
    """返回 {"domain","action","confidence","source","reason"}。模型优先，规则兜底。"""
    raw = str(text or "").strip()
    key = re.sub(r"\s+", " ", raw.lower())[:200]
    hit = _INTENT_CACHE.get(key)
    if hit and time.time() - hit[0] < _INTENT_CACHE_TTL:
        return dict(hit[1])
    rule = {"domain": classify_rules(raw),
            "action": ("chat" if _chat_rule(raw) else
                       "write" if write_intent(raw) else "read"),
            "confidence": 1.0, "source": "rules", "reason": ""}
    if not use_llm or not raw or not llm.available():
        return rule
    try:
        out = llm.chat([
            {"role": "system", "content": INTENT_SYSTEM},
            {"role": "user", "content": "消息：" + raw[:500]},
        ], max_tokens=200, timeout=12, temperature=0)
        val = _intent_from_json(out)
    except Exception as exc:                                   # noqa: BLE001
        print("[agent] 意图模型不可用，回退规则: %s" % str(exc)[:120], flush=True)
        return rule
    if not val:
        print("[agent] 意图模型输出无法解析，回退规则: %s" % str(out)[:120], flush=True)
        return rule
    val["source"] = "llm"
    if len(_INTENT_CACHE) >= _INTENT_CACHE_MAX:
        _INTENT_CACHE.clear()
    _INTENT_CACHE[key] = (time.time(), dict(val))
    return val


def classify(text):
    return classify_ex(text)["domain"]


# ---------------------------------------------------------------- 文案
def _num(v, unit="", digits=1):
    if v is None:
        return "无数据"
    if isinstance(v, float):
        if digits == 0 or float(v).is_integer():
            v = int(v)
        else:
            v = round(v, digits)
    return f"{v}{unit}" if unit else str(v)


def _money(v):
    try:
        return "¥{:,.0f}".format(float(v or 0))
    except (TypeError, ValueError):
        return "¥—"


def _env(results, name):
    r = results.get(name) or {}
    return r if r.get("ok") else None


def _err_notes(results):
    notes = []
    for name, r in results.items():
        if r and not r.get("ok"):
            notes.append("%s 不可用" % name)
    return ("；数据缺口：" + "、".join(notes)) if notes else ""


def text_health(results):
    d = _env(results, "health.daily")
    if not d:
        return "健康数据源暂不可用（健康应用未启动或接口失败）。"
    data = d.get("data") or {}
    cards = {c["key"]: c for c in data.get("cards") or []}
    parts = []
    if cards.get("weight", {}).get("latest") is not None:
        c = cards["weight"]
        parts.append("体重 %s%s（%s）" % (_num(c["latest"]), c.get("unit") or "",
                                         c.get("latest_date") or ""))
    if data.get("bmi") is not None:
        parts.append("BMI %s" % _num(data["bmi"]))
    ex = data.get("exercise") or {}
    if ex.get("minutes") is not None:
        parts.append("近 7 天运动 %s 天 / %s 分钟（目标 %s 分钟）"
                     % (_num(ex.get("days"), "", 0), _num(ex.get("minutes"), "", 0),
                        _num(ex.get("goal"), "", 0)))
    for key, label in (("sleep", "睡眠"), ("bp_sys", "收缩压"), ("bp_dia", "舒张压"),
                       ("steps", "步数"), ("heart", "静息心率")):
        c = cards.get(key)
        if c and c.get("latest") is not None:
            parts.append("%s %s%s" % (label, _num(c["latest"]), c.get("unit") or ""))
    head = "健康（更新至 %s）：" % (data.get("updated_at") or "未知")
    alerts = data.get("alerts") or []
    tail = ""
    if alerts:
        tail = "；提醒：" + "；".join(str(a.get("msg") or a) for a in alerts[:3])
    return head + "；".join(parts) + tail + ("｜数据偏旧" if d.get("stale") else "")


def text_wealth(results):
    d = _env(results, "wealth.net_worth")
    if not d:
        return "资产数据源暂不可用（资产盘点应用未启动或接口失败）。"
    data = d.get("data") or {}
    parts = ["净资产 %s（总资产 %s，负债 %s）"
             % (_money(data.get("net_worth")), _money(data.get("total_asset")),
                _money(data.get("total_debt")))]
    if data.get("missing"):
        parts.append("资产明细为空，先去资产盘点录入")
    rs = _env(results, "wealth.risk_state")
    if rs:
        rdata = rs.get("data") or {}
        level = {"steady": "稳健", "watch": "关注", "risk": "风险",
                 "unknown": "未知"}.get(rdata.get("level"), rdata.get("level") or "未知")
        parts.append("风险状态：%s" % level)
        if rdata.get("flags"):
            parts.append("提示：" + "；".join(rdata["flags"]))
        if rdata.get("debt_ratio") is not None:
            parts.append("负债率 %s%%、现金占比 %s%%"
                         % (round(rdata["debt_ratio"] * 100, 1),
                            round((rdata.get("cash_ratio") or 0) * 100, 1)))
    pf = _env(results, "wealth.portfolio")
    if pf and (pf.get("data") or {}).get("count"):
        parts.append("资产条目 %s 条" % pf["data"]["count"])
    return "财富：" + "；".join(parts)


def text_todo(results):
    d = _env(results, "todo.today")
    if not d:
        return "待办数据源暂不可用（待办服务未启动或接口失败）。"
    data = d.get("data") or {}
    st = data.get("stats") or {}
    parts = ["共 %s 项，未完成 %s，逾期 %s，今日到期 %s，高优先级未完成 %s"
             % (st.get("total", "—"), st.get("open", "—"), st.get("overdue", 0),
                st.get("today_due", 0), st.get("high_open", 0))]
    if data.get("dailies_total"):
        parts.append("打卡 %s/%s" % (data.get("dailies_done"), data.get("dailies_total")))
    items = (data.get("overdue") or [])[:5] + (data.get("due_today") or [])[:5]
    if items:
        parts.append("优先处理：" + "；".join(
            "%s%s" % (t.get("title"), ("（%s）" % t["due"]) if t.get("due") else "")
            for t in items[:6]))
    return "待办（%s）：" % (data.get("today") or "今天") + "；".join(parts)


def text_info(results):
    parts = []
    p = _env(results, "info.pipeline")
    if p:
        data = p.get("data") or {}
        rows = data.get("items") or []
        if rows:
            parts.append("情报 %d 条（已去重聚类）" % (data.get("count") or len(rows)))
            parts.append("重点：" + "；".join(
                "%s（%.2f）" % (x.get("title"), float(x.get("score") or 0))
                for x in rows[:4]))
    d = _env(results, "info.digest")
    if d:
        data = d.get("data") or {}
        parts.append("%s：%s（%s 条）"
                     % (data.get("date") or "最新", data.get("title") or "新闻联播",
                        data.get("item_count") or 0))
        titles = [x.get("title") for x in (data.get("items") or [])[:4] if x.get("title")]
        if titles:
            parts.append("要点：" + "；".join(titles))
    h = _env(results, "info.hotlist")
    if h:
        tops = [x.get("title") for x in (h.get("data") or {}).get("items") or []][:3]
        if tops:
            parts.append("热榜：" + " / ".join(t for t in tops if t))
    if not parts:
        return "信息源暂不可用（新闻/热榜/情报管线未启动，或本地 NewsNow 还在冷启动）。"
    return "信息：" + "；".join(parts)


def text_career(results):
    s = _env(results, "career.stats")
    parts = []
    if s:
        parts.append("已抓取 %s 条（来源 %s 个）"
                     % ((s.get("data") or {}).get("items"), (s.get("data") or {}).get("sources")))
    it = _env(results, "career.items")
    items = (it.get("data") or {}).get("items") if it else []
    if items:
        parts.append("最近：" + " / ".join(
            str(x.get("title") or "—") for x in items[:3]))
    if not parts:
        return "职业数据暂不可用或还没有抓取结果。"
    return "职业：" + "；".join(parts)


def text_crossborder(results):
    c = _env(results, "crossborder.cases")
    if not c:
        return "跨境中心未启动或接口失败。"
    data = c.get("data") or {}
    cases = data.get("cases") or []
    parts = ["案件 %d 个" % len(cases)]
    if data.get("status_counts"):
        parts.append("阶段：" + "、".join("%s %s" % (k, v)
                                        for k, v in data["status_counts"].items()))
    if data.get("docs_attention"):
        parts.append("%s 份材料需要处理" % data["docs_attention"])
    if data.get("appointments"):
        parts.append("预约 %d 个" % len(data["appointments"]))
    net = _env(results, "crossborder.network")
    renewals = (net.get("data") or {}).get("renewals") if net else []
    if renewals:
        parts.append("网络资产到期提醒 %d 个" % len(renewals))
    return "跨境：" + "；".join(parts) + "。提醒：只做信息与清单跟踪，不代填、不代签、不代交。"


def text_apps(results):
    d = _env(results, "apps.status")
    if not d:
        return "应用状态不可读。"
    data = d.get("data") or {}
    apps = data.get("apps") or []
    offline = [a["name"] for a in apps if a.get("enabled") and a.get("listening") is False]
    parts = ["%d/%d 个应用在监听" % (data.get("up") or 0, data.get("count") or 0)]
    if offline:
        parts.append("未启动：" + "、".join(offline[:8]))
    return "应用状态：" + "；".join(parts)


TEXT_FN = {"health": text_health, "wealth": text_wealth, "todo": text_todo,
           "info": text_info, "career": text_career,
           "crossborder": text_crossborder, "apps": text_apps}


def compose(domain, results):
    fn = TEXT_FN.get(domain)
    head = ""
    if domain == "general":
        chunks = [text_todo(results), text_health(results), text_wealth(results),
                  text_info(results)]
        head = "综合摘要：\n" + "\n".join("- " + c for c in chunks)
    else:
        head = fn(results) if fn else "暂时没有这一域的数据。"
    return head + _err_notes(results)


# ---------------------------------------------------------------- 写动作
def _parse_due(text):
    m = re.search(r"(\d{4}-\d{2}-\d{2})", text or "")
    if m:
        return m.group(1)
    today = datetime.now(store.TZ).date()
    for word, delta in DUE_WORDS.items():
        if word in (text or ""):
            return (today + timedelta(days=delta)).isoformat()
    return ""


def write_intent(text):
    return any(w in str(text or "") for w in WRITE_WORDS)


# 模型判定为 write、但没命中固定句式时，用这句式的动词/对象名剥出标题。
_CREATE_RE = re.compile(
    r"(?:新增|创建|新建|添加|加|记录|记下|安排|设置|建)(?:一个|个|一条|条|一下)?"
    r"(?:待办|任务|提醒|日程)?")


def parse_write(text, intent=None):
    """不产生副作用地解析写入目标；返回 None 表示这句话不该走写入。"""
    low = str(text or "")
    action = (intent or {}).get("action")
    matched = next((w for w in WRITE_WORDS if w in low), "")
    if not matched and action != "write":
        return None
    if matched in _PREFIX_WRITE_WORDS:
        title = low.split(matched, 1)[0]
    else:
        title = low.split(matched, 1)[1] if matched else low
    if not matched:
        # 模型判 write 但没有固定句式时，必须出现待办/提醒类对象，避免把「加仓」当写入
        if not any(k in low for k in ("待办", "任务", "提醒", "日程", "清单")):
            return None
        m = _CREATE_RE.search(title)
        if not m:
            return None
        title = title[m.end():]
    title = title.strip(" ：:，,。———\n\t")
    title = re.sub(r"^(帮我|帮忙|请|麻烦|一下|把|将|我需要|我要)", "", title).strip()
    if not title:
        return None
    return {"title": title[:200], "due": _parse_due(text),
            "priority": "high" if ("重要" in text or "紧急" in text or "优先" in text)
            else "mid"}


def try_write(text, steps, intent=None):
    """识别「创建待办」类意图，产出审批而不是直接写。"""
    target = parse_write(text, intent)
    if not target:
        return None
    title, due, priority = target["title"], target["due"], target["priority"]
    body = {
        "app": "agent", "action": "todo.create", "risk": "L2",
        "title": "创建待办：" + title[:40],
        "payload": {"title": title[:200], "due": due, "priority": priority,
                    "grp": "默认", "note": "由个人智能体提交，需人工批准"},
        "dry_run": {"would_create": 1, "title": title[:200], "due": due,
                    "priority": priority},
        "impact": "仅新增 1 条待办；批准后才写入，可在待办页手动删除",
        "ttl_minutes": 720,
        "target_url": tools.TODO + "/tasks",
        "method": "POST",
    }
    res, step = tools.timed(tools.create_approval, body)
    steps.append(step.as_dict())
    if not res.get("ok"):
        return "创建审批失败：%s" % (res.get("error") or "未知错误")
    return ("已生成审批 %s（%s），批准后才会写入待办。\n待批准内容：%s%s"
            % (res.get("id"), res.get("status"),
               body["dry_run"]["title"],
               ("（截止 %s）" % due) if due else ""))


# ---------------------------------------------------------------- 主入口
def answer(message, session_id=None):
    text = str(message or "").strip()
    if not text:
        return {"ok": False, "error": "消息为空"}
    sid = session_id or store.new_session(text[:60])
    store.add_message(sid, "user", text)
    intent = classify_ex(text)
    domain = intent["domain"]
    # 技能（程序性记忆）与跨会话召回：命中才用，没命中不占提示词
    matched_skills = skills_mod.match(text)
    recalled = store.recall(text, limit=3, exclude_session=sid)
    steps = []
    write_reply = try_write(text, steps, intent)
    approvals = []
    used = {}
    reasoning = ""
    if write_reply:
        reply = write_reply
        lst = tools.list_approvals("pending")
        approvals = (lst.get("items") or [])[:5] if lst.get("ok") else []
    else:
        names = DOMAIN_METRICS.get(domain) or DOMAIN_METRICS["general"]
        res, step = tools.timed(tools.batch, names, 30)
        steps.append(step.as_dict())
        results = (res.get("results") or {}) if res.get("ok") else {}
        used = {k: {"ok": v.get("ok"), "as_of": v.get("as_of"),
                    "error": v.get("error")} for k, v in results.items()}
        reply = compose(domain, results)
        reply, reasoning = _maybe_llm(text, domain, results, reply, sid,
                                      matched_skills, recalled)

    store.add_message(sid, "assistant", reply, domain, steps)
    store.touch_session(sid, domain)
    return {"ok": True, "session_id": sid, "route": domain,
            "route_label": DOMAIN_NAME.get(domain, domain),
            "intent": intent,
            "reply": reply, "steps": steps, "approvals": approvals,
            "reasoning": reasoning[:4000],
            "used": used, "llm": llm.describe(),
            "skills": skills_mod.brief(matched_skills),
            "recall": recalled}


def _maybe_llm(text, domain, results, fallback, sid, matched_skills=None, recalled=None):
    """返回 (回答, 模型思考过程)。没有模型或失败时思考过程为空。"""
    if not llm.available():
        return fallback, ""
    facts = {}
    for name, r in results.items():
        if r.get("ok"):
            facts[name] = r.get("data")
    base = ("你是工作台里的个人智能体。只能依据「数据」回答，数据里没有的就直说没有，"
            "不要编造数字，不要提供投资/医疗建议。用简洁中文，结论先行，最多 6 句。"
            "涉及跨境身份/开户时只给信息与清单，不承诺代办。")
    soul = skills_mod.soul()
    system = (soul + "\n\n" + base) if soul else base
    sk = skills_mod.prompt_block(matched_skills or [])
    if sk:
        system += "\n\n" + sk
    hist = [{"role": m["role"], "content": m["content"]}
            for m in store.messages(sid, 20)[:-1][-4:]]
    memo = ""
    if recalled:
        memo = "\n以前相关对话（只作参考，别当作新事实）：\n" + "\n".join(
            "- [%s] %s" % (r.get("at") or "", r.get("text") or "") for r in recalled[:3])
    user = "问题：%s\n领域：%s\n数据：%s%s" % (
        text, DOMAIN_NAME.get(domain, domain),
        json.dumps(facts, ensure_ascii=False)[:3000], memo)
    try:
        meta = llm.chat_meta([{"role": "system", "content": system}] + hist +
                             [{"role": "user", "content": user}])
        return (meta["content"] or fallback), meta.get("reasoning") or ""
    except Exception as exc:                                   # noqa: BLE001
        print("[agent] LLM 失败，回退规则: %s" % exc, flush=True)
        return fallback, ""


def briefing():
    names = ["todo.today", "health.daily", "wealth.net_worth", "wealth.risk_state",
             "info.pipeline", "info.digest", "info.hotlist", "crossborder.cases",
             "apps.status"]
    res, step = tools.timed(tools.batch, names, 30)
    results = (res.get("results") or {}) if res.get("ok") else {}
    sections = {
        "todo": text_todo(results), "health": text_health(results),
        "wealth": text_wealth(results), "info": text_info(results),
        "crossborder": text_crossborder(results), "apps": text_apps(results),
    }
    today = datetime.now(store.TZ).date().isoformat()
    text = "晨报 · %s\n" % today + "\n".join("- " + v for v in sections.values())
    store.memory_set("briefing:%s" % today, text, "agent")
    return {"ok": True, "date": today, "text": text, "sections": sections,
            "steps": [step.as_dict()],
            "missing": [k for k, v in results.items() if not v.get("ok")]}


def review():
    names = ["todo.today", "health.daily", "wealth.net_worth", "career.stats",
             "crossborder.cases"]
    res, _step = tools.timed(tools.batch, names, 30)
    results = (res.get("results") or {}) if res.get("ok") else {}
    text = "周复盘 · %s\n" % datetime.now(store.TZ).date().isoformat() + "\n".join(
        "- " + f(results) for f in (text_todo, text_health, text_wealth,
                                    text_career, text_crossborder))
    return {"ok": True, "text": text,
            "missing": [k for k, v in results.items() if not v.get("ok")]}
