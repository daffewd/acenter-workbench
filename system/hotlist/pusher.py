# -*- coding: utf-8 -*-
"""热榜聚合 · 热点推送器

把「**新出现的**」热榜条目推到手机（经工作台通知中枢 → 飞书）。

为什么推送要有状态，而 hotlist 本身是无状态的：
    推送的本质是「只告诉你新东西」。没有「上次推过什么」这份记忆，
    每轮都会把同一批热榜原样重推一遍 —— 那叫骚扰，不叫推送。
    所以这里维护一份 ``data/hotlist/push_state.json``：已推过的标题指纹 + 发送时间戳。

几个**刻意的**设计决定（都对应着会踩的坑）：

1. **第一次运行只建基线、不推送**。否则刚打开开关，手里立刻就是一张
   「当前热榜 TOP5」的卡片 —— 那些内容你早就知道了，第一印象就是「这功能很吵」。
   基线建好之后，只有真正新出现的条目才会推。
2. **排序按各源原排名（rank），不按热度**。热度在不同源之间**量纲不可比**：
   知乎是「3914 万热度」，微博干脆没有热度字段，而 ``parse_heat()`` 解析不出时
   返回 0 —— 按热度排会把「没有热度字段的源」整体沉底，或者更糟：拿 0 当真值排序。
   （media 那边就因为对 ``extra.hover`` 无差别用正则，把百度的一段新闻描述
   「10月11日…」解成了热度 10。）
3. **不编造热度**：``heat_text`` 为空就不显示，不做任何兜底填充。
4. **自己再限一道流**（``max_per_hour``）：热榜是「一直在动」的数据源，
   只靠通知中枢的全局限流太粗（那条是给所有应用共用的）。
5. 状态写盘用**临时文件 + os.replace**：进程被 taskkill 打断也不会留下半截 JSON。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import logging
import os
import threading
import time
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))                 # system/hotlist
ROOT = os.path.dirname(os.path.dirname(BASE))                     # gongzuotai

import newsnow_client as nn                                       # noqa: E402

logger = logging.getLogger("hotlist.pusher")

NOTIFY_CFG = os.path.join(ROOT, "data", "setting", "notify.json")
STATE_DIR = os.path.join(ROOT, "data", "hotlist")
STATE_PATH = os.path.join(STATE_DIR, "push_state.json")
NOTIFY_EVENT_URL = "http://127.0.0.1:58990/api/notify/event"

DEFAULT_SOURCES = ["weibo", "zhihu", "baidu", "douyin", "toutiao"]
MAX_SOURCES_PER_ROUND = 8        # 一輪最多拉几个源（每个源一次 HTTP + 可能冷启动）
SEEN_KEEP_DAYS = 7
SEEN_MAX = 6000
FETCH_TIMEOUT_HINT = 20

# 必须绕代理：本机进程的 urllib 会读环境变量里的 HTTP_PROXY，
# 127.0.0.1 会被劫持到一个没人监听的代理上（表现为「推送一直超时」）。
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_lock = threading.Lock()
_state_cache = {"state": None, "ts": 0.0}
_runtime = {
    "last_round_at": None,
    "last_result": "",
    "last_items": 0,
    "last_error": "",
    "rounds": 0,
    "thread": None,
    "seeded": False,
}


# ── 配置 ─────────────────────────────────────────────────────────────────────
def read_config():
    """从 data/setting/notify.json 读 hotlist 段。

    刻意**直接读文件**而不 import 工作台的 system.notify.config：
    hotlist 是对工作台解耦的只读应用（自己一个进程、零第三方依赖），
    为了几个配置项去 import 另一个应用的包不值得。缺字段一律给默认值。
    """
    raw = {}
    try:
        with open(NOTIFY_CFG, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            raw = {}
    except Exception:                                             # noqa: BLE001
        raw = {}
    h = raw.get("hotlist") if isinstance(raw.get("hotlist"), dict) else {}
    sources = [s for s in (h.get("sources") or DEFAULT_SOURCES) if isinstance(s, str) and s]
    keywords = [k for k in (h.get("keywords") or []) if isinstance(k, str) and k.strip()]
    try:
        top_k = max(1, min(int(h.get("top_k") or 5), nn.LIMIT_MAX))
    except (TypeError, ValueError):
        top_k = 5
    try:
        max_items = max(1, min(int(h.get("max_items") or 5), 20))
    except (TypeError, ValueError):
        max_items = 5
    try:
        interval = max(3, min(int(h.get("interval_minutes") or 15), 24 * 60))
    except (TypeError, ValueError):
        interval = 15
    try:
        max_per_hour = max(1, min(int(h.get("max_per_hour") or 4), 60))
    except (TypeError, ValueError):
        max_per_hour = 4
    return {
        "notify_enabled": bool(raw.get("enabled", True)),
        "enabled": bool(h.get("enabled")),
        "sources": sources[:MAX_SOURCES_PER_ROUND],
        "keywords": keywords,
        "top_k": top_k,
        "max_items": max_items,
        "interval_minutes": interval,
        "max_per_hour": max_per_hour,
        "muted": h.get("muted") if isinstance(h.get("muted"), dict) else {},
    }


# ── 状态 ─────────────────────────────────────────────────────────────────────
def load_state():
    with _lock:
        if _state_cache["state"] is not None:
            return _state_cache["state"]
    state = {"seen": {}, "sent": [], "seeded": False, "updated_at": ""}
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as fh:
            got = json.load(fh)
        if isinstance(got, dict):
            state["seen"] = got.get("seen") if isinstance(got.get("seen"), dict) else {}
            state["sent"] = got.get("sent") if isinstance(got.get("sent"), list) else []
            state["seeded"] = bool(got.get("seeded"))
    except Exception:                                             # noqa: BLE001
        pass
    with _lock:
        _state_cache["state"] = state
    return state


def save_state(state):
    """写盘：临时文件 + os.replace（原子替换，不怕被 taskkill 打断）。"""
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        state["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_PATH)
    except Exception as exc:                                      # noqa: BLE001
        logger.warning("推送状态落盘失败: %s", exc)


def _prune(state):
    """清掉过期指纹，避免长跑之后状态文件无限增长。"""
    cutoff = time.time() - SEEN_KEEP_DAYS * 86400
    seen = state.get("seen") or {}
    for key in [k for k, v in seen.items() if not isinstance(v, (int, float)) or v < cutoff]:
        seen.pop(key, None)
    if len(seen) > SEEN_MAX:
        for key, _v in sorted(seen.items(), key=lambda kv: kv[1])[:len(seen) - SEEN_MAX]:
            seen.pop(key, None)
    sent = [t for t in (state.get("sent") or []) if isinstance(t, (int, float)) and t >= cutoff]
    state["seen"], state["sent"] = seen, sent


def _fingerprint(source_id, title):
    raw = ("%s|%s" % (source_id, (title or "").strip().lower())).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:16]


# ── 取数 ─────────────────────────────────────────────────────────────────────
def _fetch_source(source_id, top_k):
    """拉一个源的热榜。失败返回 []，绝不抛出去（推送是辅助功能）。"""
    try:
        data = nn.fetch_hot(source_id, limit=top_k)
    except Exception as exc:                                      # noqa: BLE001
        logger.info("推送取数失败 %s: %s", source_id, str(exc)[:160])
        return []
    out = []
    for item in (data.get("items") or [])[:top_k]:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        out.append({
            "source": source_id,
            "source_label": item.get("source_label") or item.get("source_name") or source_id,
            "rank": item.get("rank"),
            "title": title,
            "heat_text": item.get("heat_text") or "",     # 解析不出就留空，不编造
            "url": item.get("url") or "",
        })
    return out


def _candidates(cfg):
    """收集候选：按源**轮转**取前几条（rank 1、2、3…），让卡片混着多个源。

    同一个源连出 5 条会把卡片变成「微博专场」，轮转能保证每个源都有露脸机会。
    """
    today = datetime.date.today().isoformat()
    sources = [s for s in cfg["sources"]
               if (cfg["muted"].get(s) or "") != today]
    if not sources:
        return [], 0
    per_source = {}
    for sid in sources:
        per_source[sid] = _fetch_source(sid, cfg["top_k"])
    keywords = [k.strip().lower() for k in cfg["keywords"]]
    ordered = []
    for idx in range(cfg["top_k"]):
        for sid in sources:
            rows = per_source.get(sid) or []
            if idx >= len(rows):
                continue
            item = rows[idx]
            if keywords and not any(k in item["title"].lower() for k in keywords):
                continue
            ordered.append(item)
    return ordered, len([s for s in sources if per_source.get(s)])


# ── 一轮推送 ─────────────────────────────────────────────────────────────────
def run_round(manual=False):
    """跑一轮。返回 (ok, 说明)。manual=True 表示界面「立即推一次」。"""
    cfg = read_config()
    with _lock:
        _runtime["rounds"] += 1
    if not cfg["enabled"]:
        return False, "热点推送未开启（设置 → 通知推送）"
    if not cfg["notify_enabled"]:
        return False, "通知中枢已总开关关闭（notify.json 的 enabled=false）"

    state = load_state()
    _prune(state)
    now = time.time()

    # 自己的限流：热榜一直在动，只靠通知中枢的全局限流太粗
    hour_ago = now - 3600
    sent_recent = [t for t in state.get("sent") or [] if t >= hour_ago]
    if not manual and len(sent_recent) >= cfg["max_per_hour"]:
        return False, "本小时已推 %d 条（上限 %d），跳过本轮" % (len(sent_recent), cfg["max_per_hour"])

    items, ok_sources = _candidates(cfg)
    if not items:
        with _lock:
            _runtime.update({"last_round_at": datetime.datetime.now().isoformat(timespec="seconds"),
                             "last_result": "本轮没有取到热榜数据", "last_items": 0})
        return False, "没有取到热榜数据（数据源可能还在启动，冷启动约 50 秒）"

    # 第一次运行只建基线：把当前榜单记成「已见」，不发卡片。
    # 不这么做的话，开开关的瞬间就会收到一张「当前热榜 TOP5」——那些你本来就知道。
    if not state.get("seeded"):
        for item in items:
            state["seen"][_fingerprint(item["source"], item["title"])] = now
        state["seeded"] = True
        save_state(state)
        with _lock:
            _runtime["seeded"] = True
            _runtime.update({"last_round_at": datetime.datetime.now().isoformat(timespec="seconds"),
                             "last_result": "首次运行：已建立基线 %d 条，暂不推送" % len(items),
                             "last_items": 0})
        logger.info("热点推送：首次运行建立基线，记录 %d 条，不推送", len(items))
        return True, "首次运行：已记录当前榜单 %d 条作为基线，之后只推新出现的" % len(items)

    fresh = [it for it in items
             if _fingerprint(it["source"], it["title"]) not in state["seen"]]
    if not fresh:
        with _lock:
            _runtime.update({"last_round_at": datetime.datetime.now().isoformat(timespec="seconds"),
                             "last_result": "本轮没有新热点", "last_items": 0})
        return False, "本轮没有新热点（已跟踪 %d 条）" % len(state["seen"])

    batch = fresh[:cfg["max_items"]]
    ok, detail = _submit(batch, total_fresh=len(fresh), ok_sources=ok_sources)
    if ok:
        for item in batch:
            state["seen"][_fingerprint(item["source"], item["title"])] = now
        state["sent"] = sent_recent + [now]
        save_state(state)
    with _lock:
        _runtime.update({"last_round_at": datetime.datetime.now().isoformat(timespec="seconds"),
                         "last_result": ("已推 %d 条新热点" % len(batch)) if ok else detail,
                         "last_items": len(batch) if ok else 0,
                         "last_error": "" if ok else detail})
    logger.info("热点推送：%s（新 %d 条，取 %d 条）", detail, len(fresh), len(batch))
    return ok, detail


def _submit(batch, total_fresh, ok_sources):
    """投给工作台通知中枢。"""
    fp = hashlib.sha1("".join(
        _fingerprint(it["source"], it["title"]) for it in batch).encode()).hexdigest()[:12]
    payload = {
        "app": "hotlist",
        "event": "hotlist.digest",
        "template": "hotlist_digest",
        "level": "info",
        "title": "热榜速递 · %d 条新热点" % len(batch),
        "dedup_key": "hotlist.digest:%s" % fp,
        "data": {
            "title": "热榜速递 · %d 条新热点" % (total_fresh if total_fresh > len(batch) else len(batch)),
            "items": [{"source": it["source"], "source_label": it["source_label"],
                       "rank": it["rank"], "title": it["title"],
                       "heat_text": it["heat_text"]} for it in batch],
            "sources_ok": ok_sources,
        },
    }
    try:
        req = urllib.request.Request(
            NOTIFY_EVENT_URL,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST")
        req.add_header("Content-Type", "application/json; charset=utf-8")
        with _opener.open(req, timeout=8) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
        if body.get("ok"):
            return True, "已推 %d 条新热点" % len(batch)
        return False, "通知中枢拒收：%s" % body.get("msg")
    except Exception as exc:                                      # noqa: BLE001
        return False, "投递失败（工作台没启动？）：%s" % str(exc)[:120]


# ── 线程 ─────────────────────────────────────────────────────────────────────
_wake = threading.Event()


def push_now():
    """界面「立即推一次」：忽略间隔与自限流，立刻跑一轮。"""
    _wake.set()
    return run_round(manual=True)


def _loop():
    while True:
        try:
            cfg = read_config()
            interval = cfg["interval_minutes"] * 60
            if cfg["enabled"]:
                run_round()
            # 用 Event.wait 代替 sleep：界面点「立即推一次」能马上插队
            _wake.wait(timeout=interval)
            _wake.clear()
        except Exception as exc:                                  # noqa: BLE001
            with _lock:
                _runtime["last_error"] = "%s: %s" % (type(exc).__name__, exc)
            logger.warning("推送循环异常: %s", exc)
            time.sleep(60)


def start():
    """启动推送线程（幂等）。"""
    with _lock:
        if _runtime["thread"] and _runtime["thread"].is_alive():
            return False
        t = threading.Thread(target=_loop, name="hotlist-pusher", daemon=True)
        _runtime["thread"] = t
    t.start()
    logger.info("热点推送线程已启动（默认关闭，去 设置 → 通知推送 打开）")
    return True


def status():
    cfg = read_config()
    state = load_state()
    now = time.time()
    with _lock:
        rt = dict(_runtime)
    return {
        "enabled": cfg["enabled"],
        "sources": cfg["sources"],
        "keywords": cfg["keywords"],
        "top_k": cfg["top_k"],
        "max_items": cfg["max_items"],
        "interval_minutes": cfg["interval_minutes"],
        "max_per_hour": cfg["max_per_hour"],
        "muted": {k: v for k, v in cfg["muted"].items()
                  if v == datetime.date.today().isoformat()},
        "seeded": bool(state.get("seeded")),
        "tracked": len(state.get("seen") or {}),
        "sent_last_hour": len([t for t in (state.get("sent") or []) if t >= now - 3600]),
        "state_path": STATE_PATH,
        "thread_alive": bool(rt["thread"] and rt["thread"].is_alive()),
        "rounds": rt["rounds"],
        "last_round_at": rt["last_round_at"],
        "last_result": rt["last_result"],
        "last_items": rt["last_items"],
        "last_error": rt["last_error"],
        "notify_config": NOTIFY_CFG,
    }
