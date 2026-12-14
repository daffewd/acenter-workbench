# -*- coding: utf-8 -*-
"""DataHub 适配器：把各应用的只读接口翻译成统一指标包。

约束：
- 只读。这里只有 GET，没有任何写操作。
- 不直连业务库（账号类库更是碰都不碰），只走应用自己暴露的 HTTP 接口。
- 单源超时 2.5s，失败抛出异常，由 server.py 包装成 error 字段，不阻塞批量。
"""
import json
import os
import re
import socket
import urllib.request
from datetime import datetime, timedelta, timezone

import local_imports          # 本地 CSV 多源接入（健康 / 银行流水）

TZ = timezone(timedelta(hours=8))
TIMEOUT = 2.5
ROOT = None          # server.py 启动时注入仓库根目录


def now_iso():
    return datetime.now(TZ).isoformat(timespec="seconds")


def _http(url, timeout=TIMEOUT):
    req = urllib.request.Request(url, method="GET")
    # 显式禁用环境代理：本机调用不该被 http_proxy 劫持
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _date_iso(s):
    """'2026-10-31' / '2026-10-31 19:51' → ISO8601（+08:00）。解析不了就返回 None。"""
    if not s:
        return None
    txt = str(s).strip().replace(" ", "T")
    try:
        dt = datetime.fromisoformat(txt)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.isoformat(timespec="seconds")


def _clamp(v, lo, hi, default):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


# ──────────────────────────────────────────────────────────────────────────
# 健康
# ──────────────────────────────────────────────────────────────────────────
def health_daily(days, _q):
    d = _http("http://127.0.0.1:58002/api/dashboard?days=%d" % _clamp(days, 2, 365, 30))
    cards = []
    missing = []
    for c in d.get("cards") or []:
        latest = c.get("latest")
        if latest is None:
            missing.append(c.get("key"))
        cards.append({"key": c.get("key"), "label": c.get("label"),
                      "unit": c.get("unit"), "latest": latest,
                      "latest_date": c.get("latest_date"),
                      "avg": c.get("avg"), "count": c.get("count")})
    prof = d.get("profile") or {}
    weight = d.get("weight") or {}
    ex = d.get("exercise") or {}
    data = {
        "updated_at": d.get("updated_at") or "",
        "profile": {"age": prof.get("age"), "height": prof.get("height"),
                    "gender": prof.get("gender"),
                    "target_weight": prof.get("target_weight"),
                    "weekly_goal_minutes": prof.get("weekly_goal_minutes")},
        "cards": cards,
        "weight": {"latest": weight.get("latest"), "delta": weight.get("delta"),
                   "target": weight.get("target"),
                   "latest_date": weight.get("latest_date")},
        "bmi": d.get("bmi"),
        "exercise": {"days": ex.get("days"), "minutes": ex.get("minutes"),
                     "goal": ex.get("goal")},
        "alerts": d.get("alerts") or [],
    }
    return {"data": data, "missing": missing, "as_of": _date_iso(d.get("updated_at")),
            "source": "health"}


def health_records(days, _q):
    d = _http("http://127.0.0.1:58002/api/records?days=%d" % _clamp(days, 1, 3650, 90))
    items = (d.get("items") or [])[:200]
    return {"data": {"count": len(items),
                     "items": [{"date": x.get("date"), "type": x.get("type"),
                                "value": x.get("value"), "note": x.get("note")}
                               for x in items]},
            "missing": [] if items else ["records"],
            "as_of": _date_iso(items[0].get("date")) if items else now_iso(),
            "source": "health"}


# ──────────────────────────────────────────────────────────────────────────
# 财富
# ──────────────────────────────────────────────────────────────────────────
def _assets_summary():
    return _http("http://127.0.0.1:58001/api/summary")


def wealth_net_worth(_days, _q):
    d = _assets_summary()
    total_asset = float(d.get("total_asset") or 0)
    total_debt = float(d.get("total_debt") or 0)
    data = {"total_asset": total_asset, "total_debt": total_debt,
            "net_worth": float(d.get("net") or 0),
            "breakdown": d.get("breakdown") or []}
    return {"data": data, "missing": [] if total_asset else ["assets"],
            "as_of": now_iso(), "source": "assets"}


def wealth_portfolio(_days, _q):
    items = (_http("http://127.0.0.1:58001/api/assets") or {}).get("items") or []
    try:
        accounts = _http("http://127.0.0.1:58001/api/fund/accounts") or []
    except Exception:
        accounts = []
    assets = [{"name": x.get("name"), "category": x.get("category"),
               "amount": x.get("amount"), "updated_at": x.get("updated_at")}
              for x in items]
    return {"data": {"count": len(assets), "assets": assets,
                     "fund_accounts": [{"id": a.get("id"), "name": a.get("name"),
                                        "currency": a.get("currency")}
                                       for a in accounts]},
            "missing": [] if assets else ["assets"],
            "as_of": _date_iso(items[0].get("updated_at")) if items else now_iso(),
            "source": "assets"}


def wealth_risk_state(_days, _q):
    """由资产快照派生：负债率、现金占比、集中度，只做提示，不做投资建议。"""
    d = _assets_summary()
    total_asset = float(d.get("total_asset") or 0)
    total_debt = float(d.get("total_debt") or 0)
    breakdown = d.get("breakdown") or []
    if not total_asset:
        return {"data": {"level": "unknown", "flags": [],
                         "debt_ratio": None, "cash_ratio": None,
                         "max_group_ratio": None},
                "missing": ["assets"], "as_of": now_iso(), "source": "datahub:derived"}
    cat = {b.get("category"): float(b.get("amount") or 0) for b in breakdown}
    cash = cat.get("cash", 0) + cat.get("deposit", 0)
    invest = cat.get("invest", 0)
    property_ = cat.get("property", 0)
    debt_ratio = total_debt / total_asset if total_asset else 0
    cash_ratio = cash / total_asset
    invest_ratio = invest / total_asset
    property_ratio = property_ / total_asset
    flags = []
    if debt_ratio > 0.5:
        flags.append("负债占比超过 50%")
    if cash_ratio < 0.1:
        flags.append("现金及存款占比低于 10%，应急金偏薄")
    if property_ratio > 0.7:
        flags.append("房产占比超过 70%，集中度高")
    if invest_ratio > 0.8:
        flags.append("投资占比超过 80%，波动敞口大")
    level = "risk" if len(flags) >= 2 else ("watch" if flags else "steady")
    return {"data": {"level": level, "flags": flags,
                     "debt_ratio": round(debt_ratio, 3),
                     "cash_ratio": round(cash_ratio, 3),
                     "invest_ratio": round(invest_ratio, 3),
                     "property_ratio": round(property_ratio, 3),
                     "max_group_ratio": round(max([cash_ratio, invest_ratio,
                                                    property_ratio, 0]), 3),
                     "total_asset": total_asset, "total_debt": total_debt},
            "missing": [], "as_of": now_iso(), "source": "datahub:derived"}


# ──────────────────────────────────────────────────────────────────────────
# 职业
# ──────────────────────────────────────────────────────────────────────────
def career_stats(_days, _q):
    d = _http("http://127.0.0.1:58017/api/stats")
    return {"data": {"items": d.get("items"), "sources": d.get("sources")},
            "missing": [], "as_of": now_iso(), "source": "career"}


def career_items(days, _q):
    d = _http("http://127.0.0.1:58017/api/items?limit=%d" % _clamp(days, 1, 100, 20))
    items = d.get("items") or []
    return {"data": {"count": len(items),
                     "items": [{"id": x.get("id"), "title": x.get("title"),
                                "company": x.get("company"), "city": x.get("city"),
                                "salary": x.get("salary"),
                                "created_at": x.get("created_at")}
                               for x in items]},
            "missing": [] if items else ["items"], "as_of": now_iso(),
            "source": "career"}


# ──────────────────────────────────────────────────────────────────────────
# 待办
# ──────────────────────────────────────────────────────────────────────────
def todo_today(_days, _q):
    d = _http("http://127.0.0.1:58004/bootstrap", timeout=4.0)
    today = d.get("today") or ""
    # 只取顶层任务：待办页的 stats 口径也只算顶层，子任务若混进来会和 stats 自相矛盾
    tasks = d.get("tasks") or []
    rows = [{"id": t.get("id"), "title": t.get("title"),
             "done": bool(t.get("done")), "due": t.get("due") or "",
             "priority": t.get("priority"), "grp": t.get("grp"),
             "overdue": bool(t.get("overdue"))} for t in tasks]
    due = [t for t in rows if not t["done"] and t["due"] and t["due"] <= today]
    high = [t for t in rows if not t["done"] and t["priority"] == "high"]
    return {"data": {"today": today, "stats": d.get("stats") or {},
                     "due_today": [t for t in due if not t["overdue"]][:20],
                     "overdue": [t for t in due if t["overdue"]][:20],
                     "high_open": high[:20],
                     "dailies_done": d.get("daily_done_today"),
                     "dailies_total": len(d.get("dailies") or [])},
            "missing": [], "as_of": now_iso(), "source": "todo"}


# ──────────────────────────────────────────────────────────────────────────
# 信息
# ──────────────────────────────────────────────────────────────────────────
def info_digest(_days, _q):
    d = _http("http://127.0.0.1:58019/api/dashboard", timeout=4.0)
    body = d.get("data") or {}
    ep = body.get("latest_episode") or {}
    items = body.get("latest_items") or []
    return {"data": {"date": ep.get("d"), "title": ep.get("title"),
                     "item_count": ep.get("item_count"),
                     "fetched_at": ep.get("fetched_at"),
                     "items": [{"seq": x.get("seq"), "title": x.get("title"),
                                "duration": x.get("duration")} for x in items[:10]]},
            "missing": [] if items else ["items"],
            "as_of": _date_iso(ep.get("d")), "source": "events"}


def info_hotlist(_days, _q):
    d = _http("http://127.0.0.1:58011/api/newsnow/hot?source=weibo&limit=10", timeout=4.0)
    items = d.get("items") or d.get("data") or []
    out = []
    for x in items if isinstance(items, list) else []:
        out.append({"title": x.get("title"), "url": x.get("url"),
                    "rank": x.get("rank")})
    return {"data": {"count": len(out), "items": out[:10],
                     "server_running": d.get("server_running")},
            "missing": [] if out else ["items"], "as_of": now_iso(),
            "source": "hotlist"}


def info_pipeline(days, _q):
    """情报采集管线摘要：去重聚类后的高分事件（可解释 why）。"""
    hours = _clamp(days, 12, 168, 48)
    d = _http("http://127.0.0.1:58025/api/ingest/digest?hours=%d&limit=8" % hours,
              timeout=4.0)
    items = d.get("items") or []
    rows = [{"cluster_id": x.get("cluster_id"), "title": x.get("title"),
             "score": x.get("score"), "item_count": x.get("item_count"),
             "sources": x.get("sources"), "topics": x.get("topics"),
             "why": x.get("why"), "url": (x.get("best") or {}).get("url"),
             "published_at": (x.get("best") or {}).get("published_at")}
            for x in items]
    return {"data": {"count": d.get("count"), "items": rows},
            "missing": [] if rows else ["items"], "as_of": now_iso(),
            "source": "ingest"}


# ──────────────────────────────────────────────────────────────────────────
# 应用状态 / 跨境
# ──────────────────────────────────────────────────────────────────────────
def _port_open(port):
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.2):
            return True
    except Exception:
        return False


def apps_status(_days, _q):
    path = "%s/app/apps.json" % ROOT
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    apps = []
    for a in cfg.get("apps") or []:
        port = a.get("port")
        listening = _port_open(port) if port else None
        apps.append({"id": a.get("id"), "name": a.get("name"), "port": port,
                     "enabled": bool(a.get("enabled")), "listening": listening,
                     "autostart": bool(a.get("autostart")),
                     "health_url": a.get("health_url")})
    return {"data": {"count": len(apps),
                     "up": sum(1 for x in apps if x["listening"]),
                     "apps": apps},
            "missing": [], "as_of": now_iso(), "source": "workbench"}


def crossborder_cases(_days, _q):
    d = _http("http://127.0.0.1:58026/api/cb/overview")
    return {"data": {"cases": d.get("cases") or [],
                     "status_counts": d.get("status_counts") or {},
                     "docs_attention": d.get("docs_attention"),
                     "appointments": d.get("appointments") or [],
                     "renewals": d.get("renewals") or [],
                     "policy": d.get("policy") or []},
            "missing": [], "as_of": now_iso(), "source": "crossborder"}


def crossborder_network(_days, _q):
    d = _http("http://127.0.0.1:58026/api/cb/network/renewals")
    items = d.get("items") if isinstance(d, dict) else d
    return {"data": {"renewals": items or []}, "missing": [],
            "as_of": now_iso(), "source": "crossborder"}


# ──────────────────────────────────────────────────────────────────────────
# 运维 / 调度 / 日历（P1-3：新增本地连接器，全部只读）
# ──────────────────────────────────────────────────────────────────────────
def ops_status(_days, _q):
    """运维总览：应用在线数、基础服务、最近备份、磁盘、待处理告警。"""
    d = _http("http://127.0.0.1:58027/api/ops/overview", timeout=4.0)
    apps = d.get("apps") or {}
    svc = d.get("services") or {}
    down = [name for name, v in svc.items() if not (v or {}).get("ok")]
    bk = d.get("backup") or {}
    latest = bk.get("latest") or {}
    disk = d.get("disk") or {}
    data = {
        "at": d.get("at"),
        "apps": {"total": apps.get("total"), "up": apps.get("up")},
        "services": {"total": len(svc), "ok": len(svc) - len(down), "down": down},
        "backup": {"count": bk.get("count"),
                   "latest_at": latest.get("created_at"),
                   "latest_ok": latest.get("ok"),
                   "latest_size": latest.get("size")},
        "disk": {"percent": disk.get("percent"),
                 "free_gb": round(float(disk.get("free") or 0) / 1073741824, 1)},
        "warnings": [str(x) for x in (d.get("warnings") or [])][:10],
    }
    return {"data": data, "missing": [] if apps.get("up") else ["apps"],
            "as_of": _date_iso(d.get("at")) or now_iso(), "source": "ops"}


def scheduler_jobs(_days, _q):
    """调度中心：任务清单 + 失败任务 + 死信条数。"""
    d = _http("http://127.0.0.1:58024/api/jobs")
    items = d.get("items") or []
    jobs = [{"id": j.get("id"), "name": j.get("name"), "type": j.get("type"),
             "enabled": bool(j.get("enabled")), "next_run_at": j.get("next_run_at"),
             "last_run_at": j.get("last_run_at"), "last_status": j.get("last_status"),
             "last_error": (j.get("last_error") or "")[:120]} for j in items[:20]]
    failing = [{"id": j["id"], "name": j["name"], "last_error": j["last_error"]}
               for j in jobs if j["last_status"] not in ("ok", "", None)]
    try:
        dl = _http("http://127.0.0.1:58024/api/dead-letter").get("items") or []
    except Exception:                                            # noqa: BLE001
        dl = []
    data = {"count": len(items), "enabled": sum(1 for j in jobs if j["enabled"]),
            "failing": failing, "dead_letters": len(dl), "jobs": jobs}
    return {"data": data, "missing": [],
            "as_of": now_iso(), "source": "scheduler"}


def _ics_files():
    """本地日历导入：data/imports/*.ics 与 data/imports/calendar/*.ics。"""
    base = os.path.join(ROOT or "", "data", "imports")
    files = []
    for folder in (base, os.path.join(base, "calendar")):
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            p = os.path.join(folder, name)
            if name.lower().endswith(".ics") and os.path.isfile(p):
                files.append(p)
    return files


def _ics_lines(text):
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    out = []
    for line in text.split("\n"):
        if line[:1] in (" ", "\t") and out:            # RFC 5545 折行续行
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def _ics_dt(raw):
    """解析 DTSTART：支持 20261106T090000Z / 20261106T090000 / 20261106。"""
    m = re.match(r"^(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2}))?(Z)?$",
                 (raw or "").strip())
    if not m:
        return None, False
    y, mo, d, hh, mi, ss, utc = m.groups()
    tz = timezone.utc if utc else TZ
    try:
        dt = datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0),
                      int(ss or 0), tzinfo=tz)
    except ValueError:
        return None, False
    return dt.astimezone(TZ), hh is None


def _ics_text(v):
    return (v or "").replace("\\,", ",").replace("\\;", ";").replace("\\n", " ").strip()


def calendar_upcoming(days, _q):
    """本地 ICS 日历：未来 N 天（默认 14 天）的日程，按开始时间排序。"""
    horizon = _clamp(days, 1, 365, 14)
    files = _ics_files()
    if not files:
        return {"data": {"count": 0, "items": [], "files": []},
                "missing": ["calendar_file"], "as_of": now_iso(), "source": "calendar"}
    now = datetime.now(TZ)
    end = now + timedelta(days=horizon)
    items = []
    for path in files[:5]:
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                lines = _ics_lines(f.read())
        except OSError:
            continue
        cur = None
        for line in lines:
            if line == "BEGIN:VEVENT":
                cur = {}
                continue
            if line == "END:VEVENT":
                if cur:
                    start, all_day = _ics_dt(cur.get("DTSTART"))
                    if start and now <= start <= end:
                        items.append({
                            "start": start.isoformat(timespec="minutes"),
                            "end": (_ics_dt(cur.get("DTEND"))[0].isoformat(timespec="minutes")
                                    if cur.get("DTEND") and _ics_dt(cur.get("DTEND"))[0] else None),
                            "title": _ics_text(cur.get("SUMMARY"))[:120] or "（无标题）",
                            "location": _ics_text(cur.get("LOCATION"))[:80],
                            "all_day": all_day,
                        })
                cur = None
                continue
            if cur is not None and ":" in line:
                key = line.split(":", 1)[0].split(";", 1)[0].strip().upper()
                if key in ("DTSTART", "DTEND", "SUMMARY", "LOCATION"):
                    cur[key] = line.split(":", 1)[1]
    items.sort(key=lambda x: x["start"])
    seen, uniq = set(), []
    for it in items:
        key = (it["start"], it["title"])
        if key not in seen:
            seen.add(key)
            uniq.append(it)
    data = {"count": len(uniq), "items": uniq[:30],
            "horizon_days": horizon,
            "files": [os.path.basename(p) for p in files[:5]]}
    return {"data": data, "missing": [] if uniq else ["upcoming_events"],
            "as_of": now.isoformat(timespec="seconds"), "source": "calendar"}


def health_imports(days, _q):
    """健康 CSV 多源接入：data/imports/health/*.csv（Apple/华为/小米/通用）。"""
    return local_imports.health_summary(_clamp(days, 7, 365, 30), ROOT)


def wealth_bank_flows(days, _q):
    """银行流水多源接入：data/imports/bank/*.csv（银行/支付宝/微信/通用）。"""
    return local_imports.bank_summary(_clamp(days, 7, 730, 30), ROOT)



# ──────────────────────────────────────────────────────────────────────────
# 食品安全
# ──────────────────────────────────────────────────────────────────────────
def foodsafe_summary(_days, _q):
    """食品安全助手概览：今日摄入 + 近期风险 + 最新资讯（只读）。"""
    d = _http("http://127.0.0.1:%d/api/summary", timeout=4.0)
    return {"data": {"today": d.get("today") or {},
                     "dri_pct": d.get("dri_pct") or {},
                     "high_risk_recent": d.get("high_risk_recent") or 0,
                     "recent": d.get("recent") or [],
                     "news_latest": d.get("news_latest") or "",
                     "counts": d.get("counts") or {}},
            "missing": [], "as_of": now_iso(), "source": "foodsafe"}

ADAPTERS = {
    "health.daily": health_daily,
    "health.records": health_records,
    "health.imports": health_imports,
    "wealth.net_worth": wealth_net_worth,
    "wealth.portfolio": wealth_portfolio,
    "wealth.risk_state": wealth_risk_state,
    "wealth.bank_flows": wealth_bank_flows,
    "career.stats": career_stats,
    "career.items": career_items,
    "todo.today": todo_today,
    "info.digest": info_digest,
    "info.hotlist": info_hotlist,
    "info.pipeline": info_pipeline,
    "apps.status": apps_status,
    "crossborder.cases": crossborder_cases,
    "crossborder.network": crossborder_network,
    "ops.status": ops_status,
    "scheduler.jobs": scheduler_jobs,
    "calendar.upcoming": calendar_upcoming,
    "foodsafe.summary": foodsafe_summary,
}
