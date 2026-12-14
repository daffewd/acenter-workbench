# -*- coding: utf-8 -*-
"""桌面卡片 · 扩展聚合器（system/widgets.py）

主进程 server.py 里的 _card_* 一族覆盖的是「数据就在自己进程/自己库里」的应用。
2026-11-08 这一批 13 个应用（tsp / password / black / weather / feishu / tvremote /
gktv / crossborder / datahub / scheduler / agent / ingest / ops）在卡片里显示的是
「暂无数据源」—— 它们其实**都有真数据**，只是主进程没去取。

口径（与 server.py 里已有的 builder 保持一致）：
  * 数据一律在**后端**聚合完再给前端，前端零运算；
  * 子服务没起 → 如实说明「未运行 / 数据未就绪」，**不编数字**；
  * 只读：只调子服务的 GET 接口、只以 mode=ro 打开子应用的库，不写任何东西；
  * 每张卡都尽量给出「值得看」的内容，而不是一句「暂无数据」。

返回结构见 static/dock.js 的 appCardHtml()：
    {ok, note, metrics:[{k,v,cls}], rows:[{l,r,s,u}], rowsFill, spark, bars, ring}
  * rows[].u 有值 → 前端点这一行直接打开原文（热榜卡已在用同一套逻辑）。
  * 行首状态点取值：ok / warn / danger / up / down / off。
"""
import datetime
import glob
import json
import os
import socket
import sqlite3
import threading
import time
import urllib.request
from urllib.parse import urlsplit

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 全部走直连：本机 HTTP_PROXY 会把 127.0.0.1 的请求也代理出去，必然失败。
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ── 小工具 ─────────────────────────────────────────────────────────────────────

def _local_gate(url, timeout=0.25):
    """本机子服务没监听时立刻失败：Windows 上连未监听端口要等 ~2s 才返回。

    这些卡片和别的卡一起并行聚合，最慢的一张决定整屏首屏时间，
    没必要为没启动的服务白等满超时。
    """
    try:
        parts = urlsplit(url)
    except Exception:
        return
    host = (parts.hostname or "").lower()
    port = parts.port
    if host not in ("127.0.0.1", "localhost", "::1") or not port:
        return
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return
    except OSError:
        raise TimeoutError("本机端口 %d 未监听" % port)


def _get(url, timeout=3.0):
    """GET 一个 JSON 接口。超时/连接失败都抛异常，由调用方决定怎么降级。"""
    _local_gate(url)
    req = urllib.request.Request(url, headers={"User-Agent": "workbench/1.0"})
    with _OPENER.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _clip(s, n=16):
    s = str(s or "")
    return s if len(s) <= n else s[: n - 1] + "…"


def _ro(db_path):
    """只读打开一个 SQLite 库；不存在返回 None。"""
    if not os.path.exists(db_path):
        return None
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True, timeout=3)
    except Exception:
        return None
    conn.row_factory = sqlite3.Row
    return conn


def _count(conn, sql, args=()):
    if conn is None:
        return 0
    try:
        return int(conn.execute(sql, args).fetchone()[0] or 0)
    except Exception:
        return 0


def _rows(conn, sql, args=()):
    if conn is None:
        return []
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    except Exception:
        return []


def _num(v, digits=0, dash="—"):
    if v is None:
        return dash
    try:
        return ("%." + str(digits) + "f") % float(v)
    except (TypeError, ValueError):
        return dash


def _dur(seconds):
    """秒 → 「3天2小时」/「12分钟」/「45秒」。"""
    try:
        s = int(float(seconds))
    except (TypeError, ValueError):
        return "—"
    if s <= 0:
        return "刚启动"
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return "%d天%d小时" % (d, h)
    if h:
        return "%d小时%d分" % (h, m)
    if m:
        return "%d分钟" % m
    return "%d秒" % s


def _hhmm(iso):
    """ISO / 'YYYY-MM-DD HH:MM:SS' → '11-07 19:00'。"""
    s = str(iso or "").strip()
    if not s:
        return "—"
    s = s.replace("T", " ")
    if len(s) >= 16:
        return s[5:16].replace("-", "-")
    return s


def _date(iso):
    s = str(iso or "").strip().replace("T", " ")
    return s[:10] if len(s) >= 10 else "—"


def _md(iso):
    """日期 → '09-23'（卡片里的格子只有 1/3 宽，完整日期放不下）。"""
    s = str(iso or "").strip().replace("T", " ")
    return s[5:10] if len(s) >= 10 else "—"


def _epoch(secs):
    """Unix 时间戳 → '10-27 15:12'。非数字原样返回。"""
    try:
        dt = datetime.datetime.fromtimestamp(float(secs))
    except (TypeError, ValueError, OSError):
        return str(secs or "—")
    return dt.strftime("%m-%d %H:%M")


def _fail(note):
    """统一的「取不到数据」形态（前端渲染成大号居中文案）。"""
    return {"ok": False, "note": note, "metrics": [], "rows": [], "ring": None, "bars": []}


def _card(note, metrics=None, rows=None, **extra):
    out = {"ok": True, "note": note, "metrics": metrics or [], "rows": rows or [],
           "ring": None, "bars": []}
    out.update(extra)
    return out


# ── 1. Tick Stock 量化面板 ─────────────────────────────────────────────────────
# 服务 :3018 在金融看板里以 iframe 打开。卡片不碰它的选股/回测接口（那些很重），
# 只问一句 /health，再直接读它自己的 job_store —— 服务没起也能看到上次同步到哪。

TSP_API = "http://127.0.0.1:3018"
TSP_JOB_DIR = os.path.join(BASE_DIR, "system", "tsp", "data", "job_store")


def _latest_tsp_job():
    """最近一次同步任务（job_store 里按时间挑最新的那个）。"""
    best, best_ts = None, ""
    for path in glob.glob(os.path.join(TSP_JOB_DIR, "*.json")):
        try:
            with open(path, "r", encoding="utf-8") as f:
                j = json.load(f)
        except Exception:
            continue
        ts = str(j.get("finished_at") or j.get("last_progress_at")
                 or j.get("started_at") or "")
        if ts >= best_ts:
            best, best_ts = j, ts
    return best, best_ts


def card_tsp():
    try:
        health = _get(TSP_API + "/health", 1.5)
    except Exception:
        health = None
    job, job_ts = _latest_tsp_job()

    mode = (health or {}).get("mode") or ""
    mode_txt = {"none": "未配置 Key", "free": "免费档",
                "api_key": "付费档"}.get(mode, mode or ("未知" if health else "未运行"))
    status = (job or {}).get("status") or ""
    status_txt = {"succeeded": "已同步", "failed": "同步失败",
                  "running": "同步中"}.get(status, status or "无记录")

    metrics = [
        {"k": "版本", "v": _clip((health or {}).get("version") or "—", 10)},
        {"k": "数据档位", "v": mode_txt},
        {"k": "最近同步", "v": _md(job_ts) if job_ts else "—"},
    ]
    rows = []
    res = (job or {}).get("result") or {}
    if job:
        rows.append({"l": "任务状态", "r": status_txt,
                     "s": "ok" if status == "succeeded" else "warn" if status == "running" else "danger"})
    if res.get("instruments_rows"):
        rows.append({"l": "标的维表", "r": "%d 只" % int(res["instruments_rows"]), "s": "ok"})
    if job.get("duration_s"):
        rows.append({"l": "耗时", "r": _dur(job.get("duration_s")), "s": "off"})
    rows.append({"l": "数据目录", "r": "system/tsp/data", "s": "off"})

    note = ("面板运行中" if health else "量化面板未运行")
    if job_ts:
        note += " · 最近同步 " + _date(job_ts)
    return _card(note, metrics, rows)


# ── 2. 密码生成器 ─────────────────────────────────────────────────────────────
# 服务 :58008 按需起（autostart=false），但历史库在本地，卡片直接只读它。

PASSWORD_DB = os.path.join(BASE_DIR, "data", "password", "password.db")


def card_password():
    conn = _ro(PASSWORD_DB)
    if conn is None:
        return _fail("密码生成器暂无历史记录")
    try:
        total = _count(conn, "SELECT COUNT(*) FROM records")
        enc = _count(conn, "SELECT COUNT(*) FROM records WHERE kind='encrypt'")
        dec = _count(conn, "SELECT COUNT(*) FROM records WHERE kind='decrypt'")
        recent = _rows(conn, "SELECT kind,label,created_at FROM records "
                             "ORDER BY id DESC LIMIT 3")
    finally:
        conn.close()

    kind_txt = {"encrypt": "加密", "decrypt": "解密"}
    rows = [{"l": kind_txt.get(r.get("kind"), r.get("kind") or "记录"),
             "r": _hhmm(r.get("created_at")),
             "s": "ok"} for r in recent]
    metrics = [
        {"k": "历史记录", "v": str(total)},
        {"k": "加密", "v": str(enc)},
        {"k": "解密", "v": str(dec)},
    ]
    return _card("AES-256-GCM · 本地历史 %d 条" % total, metrics, rows)


# ── 3. 息屏 ───────────────────────────────────────────────────────────────────
# 这个应用本身就是「一块黑屏」，没有数据可言 —— 卡片只报运行状态和用法。

BLACK_API = "http://127.0.0.1:58009"


def card_black():
    try:
        h = _get(BLACK_API + "/api/health", 1.5)
        up = bool(h.get("ok", True))
    except Exception:
        up = False
    metrics = [
        {"k": "服务", "v": "运行中" if up else "已停止", "cls": "ok" if up else ""},
        {"k": "端口", "v": "58009"},
    ]
    rows = [
        {"l": "用途", "r": "整屏纯黑", "s": "off"},
        {"l": "退出", "r": "按任意键", "s": "off"},
    ]
    return _card("一键熄屏 · 几乎不发光", metrics, rows)


# ── 4. 天气穿搭 ───────────────────────────────────────────────────────────────
# 天气服务在仓库外（D:/code/<project>/weather-agent），/weather?days=N 直接给逐日预报。
#
# 为什么这里要缓存：桌面每 60 秒整屏刷一次卡片（dock.js 的 renderAppCards），
# 每次都会走到这张卡。原来没有缓存 → 每分钟都去敲一次天气上游。
# 和风那笔账（一个月 6 万多次请求）就是这么来的；换成免费源后这层缓存
# 也省掉大量无谓的本机 HTTP 往返。天气本身 10 分钟内也不会变。
WEATHER_API = "http://127.0.0.1:58010"
_WEATHER_TTL = 600.0          # 10 分钟，和 server.py 里 clock 天气缓存同口径
_weather_card_cache = {"at": 0.0, "data": None}
_weather_card_lock = threading.Lock()


def card_weather():
    now = time.time()
    with _weather_card_lock:
        c = _weather_card_cache
        if c["data"] is not None and now - c["at"] < _WEATHER_TTL:
            return c["data"]
    try:
        w = _get(WEATHER_API + "/weather?days=3", 4.0)
    except Exception:
        return _fail("天气服务未运行")
    daily = w.get("daily") or []
    if not daily:
        return _fail("天气数据尚未就绪")

    today = daily[0]
    t_min, t_max = today.get("temp_min"), today.get("temp_max")
    temp = ("%s°~%s°" % (_num(t_min), _num(t_max))) if t_min is not None else "—"
    metrics = [
        {"k": "气温", "v": temp},
        {"k": "天气", "v": str(today.get("text") or "—")},
        {"k": "湿度", "v": "%s%%" % _num(today.get("humidity"))},
        {"k": "降水概率", "v": "%s%%" % _num(today.get("precip_prob"))},
    ]
    rows = []
    for d in daily[1:4]:
        lo, hi = d.get("temp_min"), d.get("temp_max")
        rng = ("%s°~%s°" % (_num(lo), _num(hi))) if lo is not None else "—"
        rows.append({"l": str(d.get("date") or "")[5:] or "—",
                     "r": "%s %s" % (d.get("text") or "", rng),
                     "s": "warn" if (d.get("precip_prob") or 0) >= 50 else "ok"})
    degraded = w.get("degraded")
    note = str(w.get("city") or "") or "当前位置"
    if degraded:
        note += " · 数据降级"
    out = _card(note, metrics, rows)
    with _weather_card_lock:
        _weather_card_cache.update({"at": now, "data": out})
    return out


# ── 5. 飞书桥 ─────────────────────────────────────────────────────────────────
# 入站长连接在 system/feishu（独立进程，有自己的 venv）；出站在主进程的通知中枢。
# 两边都要看：长连接决定「按钮能不能点回来」，中枢决定「推送发不发得出去」。

FEISHU_API = "http://127.0.0.1:58013"


def card_feishu():
    try:
        st = _get(FEISHU_API + "/api/feishu/status", 2.0)
    except Exception:
        return _fail("飞书桥未运行")

    connected = bool(st.get("connected"))
    events = st.get("events") or 0
    actions = st.get("actions") or 0

    channel, ready, queue, sent_h, last_send, last_err = "—", False, 0, 0, None, ""
    try:
        from system.notify import hub                # 出站中枢就在主进程里，直接问它
        h = hub.status()
        channel = h.get("channel") or "—"
        ready = bool(h.get("channel_ready"))
        queue = h.get("queue") or 0
        sent_h = h.get("sent_last_hour") or 0
        last_send = h.get("last_send")
        last_err = h.get("last_error") or ""
    except Exception:
        pass
    # 渠道 id 是给代码看的（feishu_app / local / webhook…），卡片上写人话
    channel = {"feishu_app": "飞书", "local": "本地",
               "webhook": "群机器人"}.get(channel, channel)

    metrics = [
        {"k": "长连接", "v": "已连接" if connected else "未连接",
         "cls": "ok" if connected else "warn"},
        {"k": "推送渠道", "v": str(channel),
         "cls": "ok" if ready else "warn"},
        {"k": "收到事件", "v": str(events)},
        {"k": "执行动作", "v": str(actions)},
    ]
    rows = []
    if st.get("last_event_at"):
        rows.append({"l": "最近事件", "r": _hhmm(st.get("last_event_at")), "s": "ok"})
    if last_send:
        rows.append({"l": "最近推送", "r": _hhmm(last_send.get("at") or last_send.get("ts")),
                     "s": "ok" if last_send.get("ok", True) else "danger"})
    rows.append({"l": "近一小时推送", "r": "%d 条" % sent_h, "s": "off"})
    if queue:
        rows.append({"l": "待发队列", "r": "%d 条" % queue, "s": "warn"})
    allow = st.get("allow_open_ids")
    if isinstance(allow, list) and allow:
        rows.append({"l": "白名单", "r": "%d 个用户" % len(allow), "s": "off"})
    if last_err:
        rows.append({"l": "最近错误", "r": _clip(last_err, 16), "s": "danger"})

    note = "长连接已连接" if connected else "长连接未连接"
    if not st.get("app_id_configured"):
        note = "未配置飞书应用凭证"
    return _card(note, metrics, rows)


# ── 6. 电视遥控 ───────────────────────────────────────────────────────────────
# ADB 走常驻管道，按键 30~120ms；状态是后台线程 4s 刷新一次的缓存，读它不费劲。

TVREMOTE_API = "http://127.0.0.1:58020"


def card_tvremote():
    try:
        st = _get(TVREMOTE_API + "/api/status", 2.5)
    except Exception:
        return _fail("电视遥控服务未运行")

    connected = bool(st.get("connected"))
    vol = st.get("volume")
    muted = bool(st.get("muted"))
    shot = st.get("shot") or {}

    metrics = [
        {"k": "电视", "v": "已连接" if connected else "未连接",
         "cls": "ok" if connected else "warn"},
        {"k": "音量", "v": ("静音" if muted else "%s" % vol) if vol is not None else "—"},
        {"k": "截图", "v": (str(shot.get("state")) if connected else "历史缓存"),
         "cls": "ok" if (connected and shot.get("state") == "ok") else ""},
        {"k": "ADB 耗时", "v": "%sms" % _num(st.get("adb_ms"))},
    ]
    rows = []
    if st.get("model"):
        rows.append({"l": "型号", "r": _clip(st.get("model"), 16), "s": "ok"})
    if st.get("serial"):
        rows.append({"l": "序列号", "r": _clip(st.get("serial"), 16), "s": "off"})
    if st.get("focus_label"):
        rows.append({"l": "当前焦点", "r": _clip(st.get("focus_label"), 16), "s": "ok"})
    if shot.get("ts"):
        # 截图时间戳是 Unix 秒（不是 ISO 串）；电视断开时它就是上次成功的那张
        rows.append({"l": "上次截图", "r": _epoch(shot.get("ts")), "s": "off"})

    note = (st.get("focus_label") or st.get("error") or
            ("电视已连接" if connected else "电视未连接（ADB 不可达）"))
    return _card(note, metrics, rows)


# ── 7. 公考错题 · 电视 ────────────────────────────────────────────────────────
# 错题本在 data/gongkao/study/state.json，PC 端和电视端共用同一份。

GKTV_API = "http://127.0.0.1:58021"
GK_STATE = os.path.join(BASE_DIR, "data", "gongkao", "study", "state.json")


def card_gktv():
    state = {}
    try:
        with open(GK_STATE, "r", encoding="utf-8") as f:
            state = json.load(f)
    except Exception:
        state = {}
    answers = state.get("answers") or []
    wrong = state.get("wrong") or {}
    correct = sum(1 for a in answers if a.get("correct"))

    try:
        _get(GKTV_API + "/api/health", 1.5)
        tv_up = True
    except Exception:
        tv_up = False

    acc = ("%.0f%%" % (correct * 100.0 / len(answers))) if answers else "—"
    metrics = [
        {"k": "已答题", "v": str(len(answers))},
        {"k": "正确率", "v": acc, "cls": "ok" if acc != "—" and acc != "0%" else ""},
        {"k": "错题", "v": str(len(wrong)), "cls": "warn" if wrong else ""},
    ]
    items = sorted(wrong.items(),
                   key=lambda kv: kv[1].get("last_ts") or 0, reverse=True)
    # 按模块归并：错题本是按题 id 存的，直接列会一屏都是「政治理论 · 模考 错1次」
    by_mod = {}
    for qid, w in items:
        key = w.get("module") or "其它"
        rec = by_mod.setdefault(key, {"n": 0, "last": 0})
        rec["n"] += 1
        rec["last"] = max(rec["last"], w.get("last_ts") or 0)
    rows = []
    for key, rec in sorted(by_mod.items(), key=lambda kv: kv[1]["last"],
                           reverse=True)[:4]:
        rows.append({"l": _clip(key, 16), "r": "错 %d 题" % rec["n"], "s": "warn"})
    if not rows:
        rows.append({"l": "错题本", "r": "暂无错题", "s": "ok"})

    note = "电视端刷题 · 错题 %d 道" % len(wrong) if tv_up else \
           "电视端未启动 · 错题 %d 道" % len(wrong)
    return _card(note, metrics, rows)


# ── 8. 跨境中心 ───────────────────────────────────────────────────────────────
# 合规边界：只记阶段、材料状态、预约、费用与来源 —— 不代填、不代签、不代交。

CROSSBORDER_API = "http://127.0.0.1:58026"
CROSSBORDER_DB = os.path.join(BASE_DIR, "system", "crossborder", "data",
                              "crossborder.db")


def card_crossborder():
    try:
        ov = _get(CROSSBORDER_API + "/api/cb/overview", 2.5)
    except Exception:
        ov = None

    conn = _ro(CROSSBORDER_DB)
    try:
        cases = _count(conn, "SELECT COUNT(*) FROM cb_case")
        docs = _count(conn, "SELECT COUNT(*) FROM cb_document "
                            "WHERE status IS NULL OR status NOT IN ('done','archived')")
        assets = _count(conn, "SELECT COUNT(*) FROM cb_network_asset")
        policy = _count(conn, "SELECT COUNT(*) FROM cb_policy_event")
        appts = _count(conn, "SELECT COUNT(*) FROM cb_appointment")
        stages = _rows(conn, "SELECT status, COUNT(*) c FROM cb_case "
                             "GROUP BY status ORDER BY c DESC LIMIT 5")
    finally:
        if conn is not None:
            conn.close()

    metrics = [
        {"k": "在办案件", "v": str(cases), "cls": "ok" if cases else ""},
        {"k": "材料待办", "v": str(docs), "cls": "warn" if docs else ""},
        {"k": "网络资产", "v": str(assets)},
        {"k": "政策情报", "v": str(policy)},
    ]
    rows = []
    counts = (ov or {}).get("status_counts") or {}
    for stage, c in list(counts.items())[:5]:
        rows.append({"l": str(stage), "r": "%s 件" % c, "s": "ok"})
    if not rows:
        renewals = (ov or {}).get("renewals") or []
        rows.append({"l": "材料状态", "r": ("%d 项待办" % docs) if docs else "无待办",
                     "s": "warn" if docs else "off"})
        rows.append({"l": "预约", "r": "%d 个" % appts, "s": "off"})
        rows.append({"l": "续期提醒", "r": ("%d 项" % len(renewals)) if renewals else "无",
                     "s": "off"})

    note = ("%d 个在办案件 · 只跟踪不代办" % cases) if cases else "暂无在办案件 · 只跟踪不代办"
    return _card(note, metrics, rows)


# ── 9. 数据网关 ───────────────────────────────────────────────────────────────
# 统一只读数据访问层：指标目录 + TTL 缓存 + 适配器健康。卡片报的是网关自己知道的状态。

DATAHUB_API = "http://127.0.0.1:58023"


def card_datahub():
    try:
        h = _get(DATAHUB_API + "/api/data/health", 3.0)
    except Exception:
        return _fail("数据网关未运行")

    cache = h.get("cache") or {}
    hits = cache.get("hits") or 0
    misses = cache.get("misses") or 0
    total = hits + misses
    hit_rate = ("%.0f%%" % (hits * 100.0 / total)) if total else "—"

    metrics = [
        {"k": "指标目录", "v": str(h.get("catalog_count") or 0)},
        {"k": "可用指标", "v": str(h.get("metrics_ok") or 0), "cls": "ok"},
        {"k": "未调用", "v": str(h.get("never_called") or 0)},
        {"k": "缓存命中", "v": hit_rate},
    ]
    adapters = h.get("adapters") or []
    bad = [a for a in adapters if not a.get("ok")]
    rows = []
    for a in bad[:4]:
        rows.append({"l": _clip(a.get("title") or a.get("metric"), 16),
                     "r": "未取数", "s": "warn"})
    for a in [a for a in adapters if a.get("ok")][:2]:
        rows.append({"l": _clip(a.get("title") or a.get("metric"), 16),
                     "r": "%sms" % _num(a.get("last_ms")), "s": "ok"})
    if not rows:
        rows.append({"l": "缓存条目", "r": "%d 条" % (cache.get("entries") or 0), "s": "off"})

    return _card("只读数据访问层 · 缓存 %d 条" % (cache.get("entries") or 0),
                 metrics, rows)


# ── 10. 调度中心 ──────────────────────────────────────────────────────────────
# 统一任务调度：cron / interval / event / manual + L0-L5 审批 + 死信。

SCHEDULER_API = "http://127.0.0.1:58024"


def card_scheduler():
    try:
        jobs = _get(SCHEDULER_API + "/api/jobs", 3.0)
    except Exception:
        return _fail("调度中心未运行")

    items = jobs.get("items") or []
    enabled = sum(1 for j in items if j.get("enabled"))
    pending, dlq = 0, 0
    try:
        health = _get(SCHEDULER_API + "/api/health", 2.0)
        pending = health.get("pending_approvals") or 0
    except Exception:
        pass
    try:
        dlq = len((_get(SCHEDULER_API + "/api/dead-letter", 2.0).get("items") or []))
    except Exception:
        pass
    failed = sum(1 for j in items if (j.get("last_status") or "") not in ("ok", "", None))

    metrics = [
        {"k": "任务", "v": str(len(items))},
        {"k": "启用", "v": str(enabled)},
        {"k": "待审批", "v": str(pending), "cls": "warn" if pending else ""},
        {"k": "死信", "v": str(dlq), "cls": "danger" if dlq else ""},
    ]
    rows = []
    for j in items[:6]:
        st = j.get("last_status") or ""
        dot = {"ok": "ok", "error": "danger", "failed": "danger",
               "running": "warn"}.get(st, "off")
        rows.append({"l": _clip(j.get("name"), 16),
                     "r": "下次 " + _hhmm(j.get("next_run_at")), "s": dot})
    if not rows:
        rows.append({"l": "任务", "r": "暂无", "s": "off"})

    note = "统一调度 · 审批 L0-L5"
    if failed:
        note += " · %d 个任务上次失败" % failed
    return _card(note, metrics, rows)


# ── 11. 个人智能体 ────────────────────────────────────────────────────────────
# 域路由 + 工具调用 + 会话记忆 + 晨报。卡片展示的是晨报各板块的摘要。

AGENT_API = "http://127.0.0.1:58022"
AGENT_SECTION_LABEL = {
    "todo": "待办", "health": "健康", "wealth": "财富",
    "info": "信息", "crossborder": "跨境", "apps": "应用状态",
}


def card_agent():
    try:
        health = _get(AGENT_API + "/api/health", 3.0)
    except Exception:
        return _fail("个人智能体未运行")

    llm = health.get("llm") or {}
    model = llm.get("model") or "未接模型"
    ready = bool(llm.get("ready"))

    sections = {}
    try:
        br = _get(AGENT_API + "/api/briefing", 6.0)
        sections = br.get("sections") or {}
        brief_date = br.get("date") or ""
    except Exception:
        brief_date = ""

    metrics = [
        # 模型名是长文本 → 走 mini 小字号（前端 .tn.mini），别把 26px 大字撑爆格子
        {"k": "模型", "v": _clip(model, 12), "cls": "mini" + (" ok" if ready else " warn")},
        {"k": "会话", "v": str(health.get("sessions") or 0)},
        {"k": "已运行", "v": _dur(health.get("uptime_seconds"))},
    ]
    rows = []
    for key, label in AGENT_SECTION_LABEL.items():
        txt = sections.get(key) or ""
        if not txt:
            continue
        head, _, tail = txt.partition("：")
        rows.append({"l": label, "r": _clip(tail or head, 16), "s": "ok"})
    if not rows:
        rows.append({"l": "晨报", "r": "尚未生成", "s": "off"})

    note = "个人智能体 · " + ("晨报 " + brief_date[5:] if brief_date else "无模型，回退规则回答")
    return _card(note, metrics, rows)


# ── 12. 情报采集 ──────────────────────────────────────────────────────────────
# 抓取 → 归一化 → 去重聚类 → 主题分类 → 相关度打分 → FTS5 索引。

INGEST_API = "http://127.0.0.1:58025"


def card_ingest():
    try:
        h = _get(INGEST_API + "/api/ingest/health", 4.0)
    except Exception:
        return _fail("情报采集未运行")

    stats = h.get("stats") or {}
    sources = h.get("sources") or []
    metrics = [
        {"k": "总条目", "v": "{:,}".format(stats.get("items_total") or 0)},
        {"k": "今日新增", "v": "{:,}".format(stats.get("items_today") or 0)},
        {"k": "聚类", "v": "{:,}".format(stats.get("clusters") or 0)},
        {"k": "连接器", "v": str(len(sources))},
    ]
    rows = []
    for c in (stats.get("top_clusters") or [])[:6]:
        rel = c.get("relevance_max")
        cnt = c.get("item_count") or 1
        rows.append({"l": _clip(c.get("title"), 16),
                     "r": ("%s · %d 条" % (_num(rel, 2), cnt)) if rel is not None
                          else "%d 条" % cnt,
                     "s": "ok"})
    if not rows:
        rows.append({"l": "聚类", "r": "暂无", "s": "off"})

    last_ok = ""
    for s in sources:
        t = s.get("last_ok_at") or ""
        if t > last_ok:
            last_ok = t
    note = "情报采集 · %d 个来源" % len(sources)
    if last_ok:
        note += " · 更新于 " + _hhmm(last_ok)
    return _card(note, metrics, rows)


# ── 13. 运维观测 ──────────────────────────────────────────────────────────────
# 应用端口/基础服务健康 + 调度任务与死信 + 请求指标 + 备份。

OPS_API = "http://127.0.0.1:58027"


def card_ops():
    try:
        o = _get(OPS_API + "/api/ops/overview", 5.0)
    except Exception:
        return _fail("运维观测未运行")

    apps = o.get("apps") or {}
    up = apps.get("up") or 0
    total = apps.get("total") or 0
    reqs = o.get("requests") or {}
    backup = o.get("backup") or {}
    sched = o.get("scheduler") or {}
    disk = o.get("disk") or {}
    warnings = o.get("warnings") or []

    metrics = [
        {"k": "在线应用", "v": "%d/%d" % (up, total),
         "cls": "ok" if up == total else "warn"},
        {"k": "备份", "v": "%d 份" % (backup.get("count") or 0)},
        {"k": "P95", "v": "%sms" % _num(reqs.get("p95_ms")),
         "cls": "warn" if (reqs.get("p95_ms") or 0) > 1000 else ""},
        {"k": "5xx", "v": str(reqs.get("s5xx") or 0),
         "cls": "danger" if (reqs.get("s5xx") or 0) else ""},
    ]
    rows = []
    for a in (apps.get("list") or []):
        if a.get("up"):
            continue
        rows.append({"l": _clip(a.get("name"), 16), "r": "未运行", "s": "warn"})
        if len(rows) >= 5:
            break
    if not rows:
        rows.append({"l": "应用", "r": "全部在线", "s": "ok"})
    if disk.get("percent"):
        rows.append({"l": "磁盘占用", "r": "%s%%" % _num(disk.get("percent"), 1),
                     "s": "danger" if disk.get("percent") >= 90 else "ok"})

    note = "可观测 · 备份 %d 份" % (backup.get("count") or 0)
    if warnings:
        note += " · %d 条告警" % len(warnings)
    if sched.get("pending_approvals"):
        note += " · %d 待审批" % sched["pending_approvals"]
    return _card(note, metrics, rows)


# ── 注册表 ────────────────────────────────────────────────────────────────────
# server.py 的 card_data() 直接查这张表；新增应用只要在这里加一行。
# ── 13. 羊毛看板 ─────────────────────────────────────────────────────────────
# 只读：只调 wool 的两个 GET 接口，**不触发**采集/扫描/推送。
WOOL_API = "http://127.0.0.1:58029"


def card_wool():
    try:
        s = _get(WOOL_API + "/api/summary", 2.5)
    except Exception as exc:
        return _card("羊毛看板未运行", [{"k": "状态", "v": "未运行", "cls": "warn"}],
                     [{"l": "提示", "r": "在设置里启动羊毛看板", "s": "off"}])
    try:
        d = _get(WOOL_API + "/api/deals?status=verified&limit=3", 2.5)
    except Exception:
        d = {}

    earned = s.get("earned")
    open_count = s.get("open_count") or 0
    expiring = s.get("expiring") or []
    drafts = s.get("draft_count") or 0

    metrics = [
        {"k": "本月已到账", "v": ("¥%s" % earned) if earned else "—",
         "cls": "ok" if earned else ""},
        {"k": "可参与", "v": str(open_count), "cls": "ok" if open_count else ""},
        {"k": "3日内截止", "v": str(len(expiring)), "cls": "warn" if expiring else ""},
        {"k": "待确认草稿", "v": str(drafts), "cls": "warn" if drafts else ""},
    ]

    rows = []
    for item in (d.get("items") or [])[:3]:
        # 金额带原单位（200000 token 不能显示成 ¥200000）——后端算好 reward_label
        label = item.get("reward_label") or ""
        if label == "—":
            label = ""
        right = " · ".join(p for p in (label, item.get("deadline_label") or "") if p)
        rows.append({"l": _clip(item.get("title") or "", 18),
                     "r": right or "可参与",
                     "s": "warn" if (item.get("deadline_in_days") is not None
                                     and item["deadline_in_days"] <= 3) else "ok",
                     "u": item.get("claim_url") or ""})
    if not rows:
        for item in expiring[:3]:
            rows.append({"l": _clip(item.get("title") or "", 18),
                         "r": item.get("deadline_label") or "即将截止",
                         "s": "warn", "u": ""})
    if not rows:
        rows.append({"l": "羊毛库", "r": "还没有可参与的条目", "s": "off"})

    note = "本月已到账 ¥%s · 待核实 %d 条" % (earned or 0, s.get("pending_verify") or 0)
    return _card(note, metrics, rows)


CARD_BUILDERS = {
    "tsp": card_tsp,
    "password": card_password,
    "black": card_black,
    "weather": card_weather,
    "feishu": card_feishu,
    "tvremote": card_tvremote,
    "gktv": card_gktv,
    "crossborder": card_crossborder,
    "datahub": card_datahub,
    "scheduler": card_scheduler,
    "agent": card_agent,
    "ingest": card_ingest,
    "ops": card_ops,
    "wool": card_wool,
}
