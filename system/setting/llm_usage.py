# -*- coding: utf-8 -*-
"""
LLM 用量与额度统计（工作台统一收口）。

为什么要有这个模块
------------------
各子应用各写一套 chat/completions，谁也不知道整个工作台一天烧了多少 token、
哪个渠道快用完了。这里做一个**唯一的事实源**：

- 采集：`record()` 由各调用点在拿到上游响应体后调一次（上游返回 usage 才记，
  没返回就只记一条 usage_missing 的调用记录 —— 绝不按字数估算 token 充数）。
- 存储：data/setting/llm_usage.db（sqlite，WAL + busy_timeout，多进程可写）。
- 额度：quotas 表，人工填各渠道的周期额度（token 数）+ 可选的历史补录基数。
- 聚合：`summary()` 给设置页出 KPI / 时序 / 渠道 / 模型 / 应用 / 最近调用。

设计取舍
--------
1. 不估算。上游不给 usage 就标 `usage_missing=1`，页面单列「未计量调用」，
   不参与 token 合计。宁可显示「未知」，也不编一个看起来合理的数字。
2. 不阻塞。任何异常都吞掉（调用方的主流程不能因为统计挂掉），失败写 stderr 一行。
3. 子应用直接 import 写库（不走 HTTP）：主进程接口都要会话 cookie，
   为了埋点给接口开白名单不值得。同机同仓库，sqlite 多进程写足够。

用法（调用方）
--------------
    from system.setting.llm_usage import record
    record(app="media", provider="agnes", model="agnes-2.5-flash",
           usage=d.get("usage"), latency_ms=1234, source="article")

`usage` 直接传上游的 usage dict（OpenAI 兼容字段都能认：
prompt_tokens / completion_tokens / total_tokens / prompt_tokens_details.cached_tokens）。
"""
import os
import sys
import json
import time
import sqlite3
import threading

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DB_PATH = os.path.join(BASE_DIR, "data", "setting", "llm_usage.db")

RETENTION_DAYS = 180          # 事件保留天数（够看半年趋势；更老的聚合数据没有意义）
_LOCK = threading.Lock()

# 已经接上埋点的调用点（代码内维护，页面用来解释「为什么某些消耗看不到」）。
# 加新埋点时顺手补一行；这里不是权威清单，只是给人看的。
INSTRUMENTS = [
    {"app": "desk_news", "label": "桌面快讯 AI", "where": "server.py::_llm_chat"},
    {"app": "todo", "label": "待办 AI 摘要 / 提炼", "where": "system/todo/todo_api.py::_chat"},
    {"app": "finacal", "label": "金融简报 / 对话", "where": "system/finacal/backend/llm_client.py"},
    {"app": "media", "label": "媒体生成 / 热点改写", "where": "llm_client(install_into_globals) + glm_hotspot_publish"},
    {"app": "gongkao", "label": "公考文书写作", "where": "system/gongkao/article_writer.py::_chat"},
    {"app": "setting", "label": "模型测试 / 测速（探针，不计入业务）", "where": "system/setting/setting_api.py"},
]

# ── AI 任务清单（任务级，一行 = 一个「用户能感知到的 AI 功能」）──────────────
# 为什么要在应用之下再分一层：finacal 一个应用里有 5 个互不相干的 AI 任务，
# 用量按应用聚合只会显示「金融看板 231 次」，看不出到底是哪个功能在烧 token。
# 归属靠 (app, source)：source 是各调用点传给 record() 的任务标记。
#   instrumented=False → 该应用目前没接埋点，只能显示「未计量」，别假装有数。
#   auto=True → 后台自己跑，页面上只有结果（这也是「看不到 AI 在动」的主因）。
TASKS = [
    {"id": "finacal.ai_decision", "app": "finacal", "source": "ai_decision",
     "label": "涨停预测 AI 复核", "auto": True,
     "entry": "涨停预测页 · 结果表的「AI 复核」列（预测落库后自动逐票跑）",
     "open": "http://127.0.0.1:58006/?feature=predictor"},
    {"id": "finacal.interpret", "app": "finacal", "source": "interpret",
     "label": "涨停预测 AI 解读", "auto": False,
     "entry": "涨停预测页 · 「AI 解读」按钮",
     "open": "http://127.0.0.1:58006/?feature=predictor"},
    {"id": "finacal.brief", "app": "finacal", "source": "brief",
     "label": "持仓 AI 逐票分析", "auto": False,
     "entry": "概览页 · 持仓情况卡「AI 逐票分析」/ 每行 AI",
     "open": "http://127.0.0.1:58006/?feature=overview"},
    {"id": "finacal.stock_ai", "app": "finacal", "source": "stock_ai",
     "label": "个股 AI 复盘", "auto": False,
     "entry": "行情 → 点某只票 → K 线详情顶栏「AI 复盘」",
     "open": "http://127.0.0.1:58006/?feature=market"},
    {"id": "finacal.dividend", "app": "finacal", "source": "dividend",
     "label": "红利股 AI 点评", "auto": False,
     "entry": "行情 → A股 → 红利股面板「AI 点评」",
     "open": "http://127.0.0.1:58006/?feature=market"},
    {"id": "finacal.legacy_chat", "app": "finacal", "source": "chat", "legacy": True,
     "label": "历史调用（任务名埋点之前）", "auto": False,
     "entry": "2026-11-10 之前 finacal 的 5 个 AI 任务共用 source=chat，"
              "库里无法回溯拆分；之后会分别记到下面各行",
     "open": ""},
    {"id": "desk_news.ai", "app": "desk_news", "source": "call",
     "label": "桌面快讯 AI 研判", "auto": True,
     "entry": "桌面右侧快讯栏的 AI 卡（10 分钟自动，可折叠）",
     "open": "http://127.0.0.1:58990/"},
    {"id": "gongkao.article", "app": "gongkao", "source": "article",
     "label": "公考文书写作 / 申论批改", "auto": False,
     "entry": "公考 → 申论真题「AI 批改」/「文书写作」/ 行测解析",
     "open": "http://127.0.0.1:58014/"},
    {"id": "media.chat", "app": "media", "source": "chat",
     "label": "媒体写作 / 热点改写", "auto": False,
     "entry": "媒体 → 发布中心（热点改写）、选题发现（AI 分析热帖）、热点 AI 解读、"
              "小红书收藏 AI 汇总、Reddit 评论草稿、抓取中心摘要",
     "open": "http://127.0.0.1:58005/"},
    {"id": "todo.note", "app": "todo", "source": "note",
     "label": "笔记 AI 分析", "auto": False,
     "entry": "待办 → 笔记 → 「AI 分析」（摘要 / 提炼待办 / 润色）",
     "open": "http://127.0.0.1:58004/"},
    {"id": "setting.probe", "app": "setting", "source": "probe", "probe": True,
     "label": "模型测试 / 测速", "auto": False,
     "entry": "设置 → 模型配置 → 测试 / 测速（探针，不计入业务合计）",
     "open": ""},
    {"id": "agent.chat", "app": "agent", "source": "", "instrumented": False,
     "label": "工作台 Agent 对话", "auto": False,
     "entry": "侧栏「Agent」· 自带 LLM 客户端，尚未接埋点",
     "open": "http://127.0.0.1:58022/"},
    {"id": "weather.wear", "app": "weather", "source": "", "instrumented": False,
     "label": "天气穿搭润色", "auto": False,
     "entry": "天气应用（:58010）· 外部目录，尚未接埋点",
     "open": "http://127.0.0.1:58010/"},
    {"id": "setting.logo_vision", "app": "logo_vision", "source": "", "instrumented": False,
     "label": "Logo 图标 AI 识别", "auto": False,
     "entry": "设置 → 图标库 AI 导入 / 批量重识别（图像模型）",
     "open": ""},
]


# ---------------------------------------------------------------- 基础设施
def _conn():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=8.0)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    c.execute("PRAGMA busy_timeout=8000")
    return c


def init():
    """建表（幂等）。任何入口都可以先调它。"""
    with _LOCK:
        c = _conn()
        try:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS usage_events (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                ts                REAL    NOT NULL,
                day               TEXT    NOT NULL,
                provider          TEXT    NOT NULL DEFAULT '',
                model             TEXT    NOT NULL DEFAULT '',
                app               TEXT    NOT NULL DEFAULT '',
                prompt_tokens     INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens      INTEGER NOT NULL DEFAULT 0,
                cached_tokens     INTEGER NOT NULL DEFAULT 0,
                latency_ms        INTEGER,
                ok                INTEGER NOT NULL DEFAULT 1,
                usage_missing     INTEGER NOT NULL DEFAULT 0,
                err               TEXT    NOT NULL DEFAULT '',
                source            TEXT    NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_ev_day      ON usage_events(day);
            CREATE INDEX IF NOT EXISTS idx_ev_provider ON usage_events(provider, day);
            CREATE INDEX IF NOT EXISTS idx_ev_app      ON usage_events(app, day);

            CREATE TABLE IF NOT EXISTS quotas (
                provider    TEXT PRIMARY KEY,
                period      TEXT    NOT NULL DEFAULT 'month',   -- month | day | total
                limit_tokens INTEGER NOT NULL DEFAULT 0,        -- 0 = 未设置额度
                used_base   INTEGER NOT NULL DEFAULT 0,         -- 启用统计之前的历史已用（人工补录）
                reset_day   INTEGER NOT NULL DEFAULT 1,         -- 周期起始日（month 用）
                expire_at   TEXT    NOT NULL DEFAULT '',        -- YYYY-MM-DD，资源包到期日
                note        TEXT    NOT NULL DEFAULT '',
                updated_at  REAL    NOT NULL DEFAULT 0
            );
            """)
            c.commit()
        finally:
            c.close()


def _day(ts=None):
    return time.strftime("%Y-%m-%d", time.localtime(ts if ts else time.time()))


def _int(v):
    try:
        return max(0, int(float(v)))
    except (TypeError, ValueError):
        return 0


def _parse_usage(usage):
    """把 OpenAI 兼容（以及少数变体）的 usage 归一成三元组。返回 None 表示没有可用数字。"""
    if not isinstance(usage, dict):
        return None
    p = _int(usage.get("prompt_tokens", usage.get("input_tokens")))
    q = _int(usage.get("completion_tokens", usage.get("output_tokens")))
    t = _int(usage.get("total_tokens"))
    # prompt/completion 都在、total 缺 → 自己加（这是唯一允许的推算，按定义相等）
    if not t and (p or q):
        t = p + q
    if not t and not p and not q:
        return None
    if not p and not q:
        p = t                      # 上游只给 total：记到 prompt，避免 total 与合计不一致
    cached = 0
    det = usage.get("prompt_tokens_details") or usage.get("input_tokens_details")
    if isinstance(det, dict):
        cached = _int(det.get("cached_tokens"))
    return p, q, t, cached


def record(app="", provider="", model="", usage=None, latency_ms=None,
           ok=True, err="", source="", ts=None):
    """记一条调用。返回 True=已记（含 usage 缺失的情形），False=写库失败。

    上游不返回 usage 时也会落一条（usage_missing=1、token 全 0），
    这样「调用次数」是准的，页面能明确显示「有 N 次调用没拿到计量」。
    """
    try:
        u = _parse_usage(usage)
        ts = float(ts if ts is not None else time.time())
        row = (
            ts, _day(ts),
            str(provider or ""), str(model or ""), str(app or ""),
            0, 0, 0, 0,
            int(latency_ms) if latency_ms is not None else None,
            1 if ok else 0,
            0 if u else 1,
            str(err or "")[:300],
            str(source or "")[:40],
        )
        if u:
            row = row[:5] + (u[0], u[1], u[2], u[3]) + row[9:]
        init()
        with _LOCK:
            c = _conn()
            try:
                c.execute("""INSERT INTO usage_events
                    (ts, day, provider, model, app, prompt_tokens, completion_tokens,
                     total_tokens, cached_tokens, latency_ms, ok, usage_missing, err, source)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", row)
                c.commit()
            finally:
                c.close()
        return True
    except Exception as exc:                     # 统计永远不能拖垮调用方
        print("[llm_usage] record failed: %s" % exc, file=sys.stderr)
        return False


def record_resp(app, provider, model, data, t0=None, ok=True, err="", source="call"):
    """从上游响应体直接记一条（调用方最省事的形式）。

    data = json.loads(响应体) 的结果；没有 usage 就只记调用次数（usage_missing=1）。
    永远不抛异常，调用方不用包 try。
    """
    usage = data.get("usage") if isinstance(data, dict) else None
    lat = int((time.time() - t0) * 1000) if t0 else None
    return record(app=app, provider=provider, model=model, usage=usage,
                  latency_ms=lat, ok=ok, err=err, source=source)


_LAST_PURGE = [0.0]


def purge():
    """删掉超过保留期的事件（聚合接口里顺手触发，一小时最多一次）。"""
    if time.time() - _LAST_PURGE[0] < 3600:
        return
    _LAST_PURGE[0] = time.time()
    try:
        init()
        cutoff = time.time() - RETENTION_DAYS * 86400
        with _LOCK:
            c = _conn()
            try:
                c.execute("DELETE FROM usage_events WHERE ts < ?", (cutoff,))
                c.commit()
            finally:
                c.close()
    except Exception:
        pass


# ---------------------------------------------------------------- 额度
def quotas_all():
    init()
    c = _conn()
    try:
        rows = c.execute("""SELECT provider, period, limit_tokens, used_base,
                                   reset_day, expire_at, note, updated_at
                            FROM quotas""").fetchall()
    finally:
        c.close()
    out = {}
    for r in rows:
        out[r[0]] = {"provider": r[0], "period": r[1] or "month",
                     "limit_tokens": int(r[2] or 0), "used_base": int(r[3] or 0),
                     "reset_day": int(r[4] or 1), "expire_at": r[5] or "",
                     "note": r[6] or "", "updated_at": r[7] or 0}
    return out


def quota_set(provider, period="month", limit_tokens=0, used_base=0,
              reset_day=1, expire_at="", note=""):
    provider = str(provider or "").strip().lower()
    if not provider:
        raise ValueError("provider 不能为空")
    if period not in ("month", "day", "total"):
        period = "month"
    init()
    with _LOCK:
        c = _conn()
        try:
            c.execute("""INSERT INTO quotas
                (provider, period, limit_tokens, used_base, reset_day, expire_at, note, updated_at)
                VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(provider) DO UPDATE SET
                    period=excluded.period, limit_tokens=excluded.limit_tokens,
                    used_base=excluded.used_base, reset_day=excluded.reset_day,
                    expire_at=excluded.expire_at, note=excluded.note,
                    updated_at=excluded.updated_at""",
                      (provider, period, _int(limit_tokens), _int(used_base),
                       max(1, min(28, _int(reset_day) or 1)), str(expire_at or "")[:20],
                       str(note or "")[:120], time.time()))
            c.commit()
        finally:
            c.close()
    return quotas_all()[provider]


def period_start(period, reset_day=1, now=None):
    """当前计费周期的起点（epoch 秒）。month 尊重 reset_day（1~28）。"""
    now = time.time() if now is None else now
    lt = time.localtime(now)
    if period == "total":
        return 0.0
    if period == "day":
        return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    # month：本月的 reset_day；今天还没到 reset_day 就退到上个月
    y, m = lt.tm_year, lt.tm_mon
    d = max(1, min(28, int(reset_day or 1)))
    if lt.tm_mday < d:
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return time.mktime((y, m, d, 0, 0, 0, 0, 0, -1))


# ---------------------------------------------------------------- 聚合
def _range_start(days):
    if days <= 0:
        return 0.0
    lt = time.localtime()
    start_day = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    return start_day - (days - 1) * 86400


def task_stats(days=7, now=None):
    """按「AI 任务」聚合：今日次数 / 窗口次数 / 窗口 tokens / 最近一次 + 模型。

    归属键 = (app, source)。source 由各调用点传给 record()，默认值没意义
    （'chat' / 'call'），所以任务表里要显式写清楚。
    库里出现、TASKS 里没登记的 (app, source) 也一并列出（标 unregistered），
    否则新埋点上线后页面会静默吞掉它，又变成「看不到」。
    """
    now = time.time() if now is None else now
    init()
    days = max(1, min(180, int(days or 7)))
    today = _day(now)
    start = now - days * 86400
    c = _conn()
    try:
        rows = c.execute("""SELECT app, source, ts, total_tokens, model, provider, ok
                            FROM usage_events WHERE ts >= ? ORDER BY ts""",
                         (start,)).fetchall()
    finally:
        c.close()

    agg = {}
    for app, source, ts, tok, model, prov, ok in rows:
        k = (app or "", source or "")
        a = agg.get(k)
        if a is None:
            a = agg[k] = {"today": 0, "calls": 0, "tokens": 0, "last": 0,
                          "model": "", "provider": "", "fail": 0}
        a["calls"] += 1
        a["tokens"] += int(tok or 0)
        if not ok:
            a["fail"] += 1
        if _day(ts) == today:
            a["today"] += 1
        if ts >= a["last"]:                     # 取窗口内最后一条的模型/渠道
            a["last"] = ts
            a["model"] = model or a["model"]
            a["provider"] = prov or a["provider"]

    def _pack(base, k):
        a = agg.get(k) or {}
        last = a.get("last") or 0
        return {
            "id": base.get("id") or ("%s.%s" % k),
            "app": base.get("app") or k[0],
            "source": base.get("source") if base.get("source") is not None else k[1],
            "label": base.get("label") or "",
            "entry": base.get("entry") or "",
            "open": base.get("open") or "",
            "auto": bool(base.get("auto")),
            "probe": bool(base.get("probe")),
            "legacy": bool(base.get("legacy")),
            "instrumented": base.get("instrumented") is not False,
            "unregistered": bool(base.get("unregistered")),
            "today": int(a.get("today") or 0),
            "calls": int(a.get("calls") or 0),
            "tokens": int(a.get("tokens") or 0),
            "fail": int(a.get("fail") or 0),
            "last_ts": last,
            "last_at": time.strftime("%m-%d %H:%M", time.localtime(last)) if last else "",
            "model": a.get("model") or "",
            "provider": a.get("provider") or "",
        }

    out, seen = [], set()
    for t in TASKS:
        k = (t.get("app") or "", t.get("source") or "")
        seen.add(k)
        out.append(_pack(t, k))
    for k, a in sorted(agg.items(), key=lambda kv: -kv[1]["calls"]):
        if k in seen:
            continue
        out.append(_pack({"label": "未登记任务 · %s" % (k[1] or k[0] or "?"),
                          "app": k[0], "source": k[1], "unregistered": True,
                          "entry": "代码里直接调了模型但没登记任务名（source=%s）" % (k[1] or "-"),
                          "open": ""}, k))
    return out


def summary(days=14, recent_n=12, now=None, include_probe=False):
    """设置页要的全部用量数据。days = 时序窗口天数（含今天）。

    include_probe=False 时排除 source='probe'（设置页的「测试 / 测速」请求）：
    那些是我们主动打的探针，混进业务用量会把「真实消耗」算高。
    探针量单独在 probe 字段里给，页面上说明一句即可。
    """
    now = time.time() if now is None else now
    purge()
    init()
    days = max(1, min(180, int(days or 14)))
    series_start = _range_start(days)
    today = _day(now)
    month_start = period_start("month", 1, now)
    F = "" if include_probe else " AND source <> 'probe'"

    c = _conn()
    try:
        def agg(where, args=()):
            r = c.execute("""SELECT COALESCE(SUM(total_tokens),0),
                                    COALESCE(SUM(prompt_tokens),0),
                                    COALESCE(SUM(completion_tokens),0),
                                    COUNT(*),
                                    COALESCE(SUM(CASE WHEN ok=0 THEN 1 ELSE 0 END),0),
                                    COALESCE(SUM(usage_missing),0)
                             FROM usage_events WHERE """ + where + F, args).fetchone()
            return {"total": int(r[0]), "prompt": int(r[1]), "completion": int(r[2]),
                    "calls": int(r[3]), "fail": int(r[4]), "missing": int(r[5])}

        kpi = {
            "today": agg("day = ?", (today,)),
            "window": agg("ts >= ?", (series_start,)),
            "month": agg("ts >= ?", (month_start,)),
            "total": agg("1=1"),
        }
        # 按天时序（补零，按时间正序）
        rows = c.execute("""SELECT day, COALESCE(SUM(prompt_tokens),0),
                                   COALESCE(SUM(completion_tokens),0),
                                   COALESCE(SUM(total_tokens),0),
                                   COUNT(*), COALESCE(SUM(usage_missing),0)
                            FROM usage_events WHERE ts >= ?""" + F + " GROUP BY day",
                         (series_start,)).fetchall()
        byday = {r[0]: r for r in rows}
        series = []
        for i in range(days):
            t = series_start + i * 86400
            d = _day(t)
            r = byday.get(d)
            series.append({"day": d,
                           "prompt": int(r[1]) if r else 0,
                           "completion": int(r[2]) if r else 0,
                           "total": int(r[3]) if r else 0,
                           "calls": int(r[4]) if r else 0,
                           "missing": int(r[5]) if r else 0})

        def group(col, where="ts >= ?", args=None, limit=12):
            args = (series_start,) if args is None else args
            return c.execute("""SELECT %s, COALESCE(SUM(total_tokens),0), COUNT(*),
                                       COALESCE(SUM(CASE WHEN ok=0 THEN 1 ELSE 0 END),0),
                                       COALESCE(SUM(usage_missing),0), MAX(ts)
                                FROM usage_events WHERE %s""" % (col, where) + F +
                             """ GROUP BY %s ORDER BY 2 DESC LIMIT ?""" % col,
                             args + (limit,)).fetchall()

        by_provider = [{"provider": r[0] or "未知", "total": int(r[1]), "calls": int(r[2]),
                        "fail": int(r[3]), "missing": int(r[4]), "last_ts": r[5]}
                       for r in group("provider")]
        by_model = [{"model": r[0] or "未知", "total": int(r[1]), "calls": int(r[2]),
                     "fail": int(r[3]), "missing": int(r[4])}
                    for r in group("model", limit=10)]
        by_app = [{"app": r[0] or "(未标注)", "total": int(r[1]), "calls": int(r[2]),
                   "fail": int(r[3]), "missing": int(r[4]), "last_ts": r[5]}
                  for r in group("app")]

        recent = [{"ts": r[0], "at": time.strftime("%m-%d %H:%M", time.localtime(r[0])),
                   "provider": r[1], "model": r[2], "app": r[3],
                   "total": int(r[4]), "latency_ms": r[5], "ok": bool(r[6]),
                   "missing": bool(r[7]), "probe": (r[9] == "probe"), "err": r[8]}
                  for r in c.execute("""SELECT ts, provider, model, app, total_tokens,
                                               latency_ms, ok, usage_missing, err, source
                                        FROM usage_events ORDER BY ts DESC LIMIT ?""",
                                     (recent_n,)).fetchall()]
        # 探针（测试 / 测速）单独一列：它们也花 token，但不算业务消耗
        probe = c.execute("""SELECT COUNT(*), COALESCE(SUM(total_tokens),0)
                             FROM usage_events WHERE source = 'probe'""").fetchone()
    finally:
        c.close()


    # 额度：已用 = 本周期内事件合计 + 人工补录基数
    quotas = quotas_all()
    qout = []
    for prov, q in quotas.items():
        start = period_start(q["period"], q["reset_day"], now)
        c2 = _conn()
        try:
            used = c2.execute("SELECT COALESCE(SUM(total_tokens),0) FROM usage_events "
                              "WHERE provider = ? AND ts >= ?" + F, (prov, start)).fetchone()[0]
        finally:
            c2.close()
        used = int(used) + q["used_base"]
        limit = q["limit_tokens"]
        qout.append({"provider": prov, "period": q["period"], "used": used,
                     "limit": limit, "pct": round(used * 100.0 / limit, 1) if limit else None,
                     "expire_at": q["expire_at"], "note": q["note"],
                     "period_start": _day(start) if start else "",
                     "configured": bool(limit)})
    qout.sort(key=lambda x: (-(x["pct"] or -1), x["provider"]))
    for p in by_provider:
        q = next((x for x in qout if x["provider"] == p["provider"]), None)
        p["quota"] = q

    # 采集覆盖：哪些应用在往里写（页面用来解释「为什么数据少」）
    sources = [{"app": a["app"], "calls": a["calls"], "last_at":
                time.strftime("%m-%d %H:%M", time.localtime(a["last_ts"])) if a["last_ts"] else ""}
               for a in by_app]

    return {"ok": True, "days": days, "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "kpi": kpi, "series": series, "by_provider": by_provider,
            "by_model": by_model, "by_app": by_app, "quotas": qout,
            "recent": recent, "sources": sources,
            "tasks": task_stats(days=days, now=now),
            "probe": {"calls": int(probe[0] or 0), "total": int(probe[1] or 0)},
            "has_data": any(x["total"] or x["calls"] for x in series)}


def fmt_tokens(n):
    """给前端复用的一套人类可读口径（后端只算数，展示格式以前端为准，这里给探针用）。"""
    n = int(n or 0)
    if n >= 1_000_000:
        return "%.2fM" % (n / 1_000_000.0)
    if n >= 10_000:
        return "%.1fK" % (n / 1000.0)
    return str(n)


if __name__ == "__main__":
    init()
    d = summary()
    print(json.dumps({k: d[k] for k in ("kpi", "has_data")}, ensure_ascii=False, indent=2))
