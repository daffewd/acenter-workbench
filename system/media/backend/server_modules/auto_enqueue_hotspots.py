# -*- coding: utf-8 -*-
# 热点自动入队：
#   定时(后台守护线程) 或 手动触发，按 热度阈值 + 领域白名单 + 关键词黑名单
#   + 政治敏感硬拦截 + 可选 GLM 可发布性评估 筛选热点，去重后进入发布队列。
# Loaded by backend/server.py into the shared Flask runtime namespace.

import json
import time
import threading
from concurrent.futures import ThreadPoolExecutor

# 复用 NewsNow 热榜抓取能力。
# server.py 通过 exec(code, globals()) 将本模块与 tasks_newsnow_hotspots 载入同一全局命名空间，
# 因此 fetch_newsnow_hot_items 已被注入，可直接使用；下方 import 仅作直接运行本文件时的兜底。
if "fetch_newsnow_hot_items" not in globals():
    try:
        from server_modules.tasks_newsnow_hotspots import fetch_newsnow_hot_items
    except Exception:  # 直接以脚本方式运行时兜底
        from tasks_newsnow_hotspots import fetch_newsnow_hot_items

# ── 每平台可覆盖的参数（其余沿用全局） ─────────────────────────────────────────
PLATFORM_OVERRIDE_KEYS = ("enabled", "min_heat", "risk_level", "style_key", "max_enqueue_per_run")


def default_platform_overrides():
    """为各发布平台生成一份带合理缺省值的覆盖参数。"""
    default_min_heat = {
        "baijiahao": 950,        # 百家号：长文，偏重高价值热点
        "weixin": 950,            # 公众号：同上
        "toutiao": 900,           # 头条文章：中等
        "toutiao_micro": 800,     # 微头条：短评，池子大、阈值低、更活跃
    }
    default_max = {
        "baijiahao": 3,
        "weixin": 2,
        "toutiao": 3,
        "toutiao_micro": 5,
    }
    overrides = {}
    for p in HOTSPOT_PUBLISH_PLATFORMS:
        overrides[p] = {
            "enabled": True,
            "min_heat": default_min_heat.get(p, 50000),
            "risk_level": "balanced",
            "style_key": "",
            "max_enqueue_per_run": default_max.get(p, 3),
        }
    return overrides


# ── 默认配置 ────────────────────────────────────────────────────────────────
DEFAULT_FILTER_RULES = [
    {"id": "political", "type": "political", "action": "block", "enabled": True, "label": "禁止政策/时政/领导人相关内容"},
    {"id": "keyword_ad", "type": "keyword", "action": "block", "enabled": True, "label": "广告/营销关键词",
     "values": ["广告", "抽奖", "带货", "直播"]},
    {"id": "domain_allow", "type": "domain", "action": "allow", "enabled": False, "label": "领域白名单（不选=不限领域）",
     "values": [], "allow_unknown": True},
]

DEFAULT_AUTO_ENQUEUE_CONFIG = {
    "enabled": False,                  # 是否启用后台定时自动入队
    "interval_minutes": 30,            # 定时轮询间隔（分钟）
    "sources": [],                     # 要拉取的热榜数据源 id 列表，空=全部可用源
    "use_glm_check": True,             # 是否用 GLM 评估可发布性
    "glm_on_error": "allow",           # allow=评估失败时放行；reject=评估失败时拦截
    "filter_rules": DEFAULT_FILTER_RULES,  # 统一的过滤规则（取代关键词黑名单/领域白名单/政治硬拦截）
    "target_platforms": ["baijiahao", "toutiao_micro"],
    "risk_level": "balanced",          # 全局默认风控（平台可单独覆盖）
    "max_enqueue_per_run": 8,          # 全局默认每轮上限（平台可单独覆盖）
    "refresh_before_run": True,        # 运行前是否刷新热榜数据（强制拉取最新）
    "platforms": default_platform_overrides(),  # 各平台独立适配参数
}

AUTO_ENQUEUE_CONFIG_KEY = "auto_enqueue_config"

NEWSNOW_DOMAINS = [
    {"value": "tech", "label": "科技"},
    {"value": "finance", "label": "财经"},
    {"value": "china", "label": "国内"},
    {"value": "world", "label": "国际"},
    {"value": "sports", "label": "体育"},
]


# ── 配置读写 ─────────────────────────────────────────────────────────────────
# ── 统一的过滤规则 ───────────────────────────────────────────────────────────
# 用一套 filter_rules 取代原来的「关键词黑名单 / 领域白名单 / 政治硬拦截」：
#   type:
#     "keyword"   关键词规则，values 为关键词列表
#     "domain"    领域规则，values 为领域 value 列表（china/world/tech/finance/sports）
#     "political" 政治敏感硬拦截（命中即排除）
#   action:
#     "block"     命中即排除（黑名单）
#     "allow"     白名单：仅放行命中项，其余排除（domain 类型使用）
#   enabled: 是否启用
#   allow_unknown: domain 白名单下，无领域来源（微博/知乎）是否放行（默认 True）
RULE_TYPE_VALUES = ("keyword", "domain", "political")
RULE_ACTION_VALUES = ("block", "allow")


def _build_filter_rules(raw):
    """清洗 / 回退 filter_rules。raw 不合法时回退到默认规则集合。"""
    if not isinstance(raw, list) or not raw:
        return [dict(r) for r in DEFAULT_FILTER_RULES]
    rules = []
    for r in raw:
        if not isinstance(r, dict):
            continue
        rtype = r.get("type")
        if rtype not in RULE_TYPE_VALUES:
            continue
        action = r.get("action") if r.get("action") in RULE_ACTION_VALUES else "block"
        rule = {
            "id": str(r.get("id") or rtype),
            "type": rtype,
            "action": action,
            "enabled": bool(r.get("enabled", True)),
            "label": str(r.get("label") or rtype),
        }
        if rtype in ("keyword", "domain"):
            rule["values"] = [str(x).strip() for x in (r.get("values") or []) if str(x).strip()]
        if rtype == "domain":
            rule["allow_unknown"] = bool(r.get("allow_unknown", True))
        rules.append(rule)
    return rules


def sanitize_auto_enqueue_config(cfg):
    cfg = dict(cfg) if isinstance(cfg, dict) else {}
    base = DEFAULT_AUTO_ENQUEUE_CONFIG
    out = {}
    for k, v in base.items():
        if k == "filter_rules":
            continue
        if isinstance(v, bool):
            out[k] = bool(cfg.get(k, v))
        elif isinstance(v, int):
            try:
                out[k] = int(cfg.get(k, v))
            except Exception:
                out[k] = v
        elif isinstance(v, list):
            val = cfg.get(k)
            out[k] = [str(x).strip() for x in val] if isinstance(val, list) else list(v)
        else:
            out[k] = cfg.get(k, v)
    # 兼容旧配置：从 keyword_blacklist / domain_whitelist 迁移为规则
    if "filter_rules" not in cfg and ("keyword_blacklist" in cfg or "domain_whitelist" in cfg):
        migrated = [dict(r) for r in DEFAULT_FILTER_RULES if r["type"] not in ("keyword", "domain")]
        kb = [str(x).strip() for x in (cfg.get("keyword_blacklist") or []) if str(x).strip()]
        if kb:
            migrated.append({"id": "kw_migrate", "type": "keyword", "action": "block",
                             "enabled": True, "label": "关键词黑名单（迁移）", "values": kb})
        dwl = [str(x).strip() for x in (cfg.get("domain_whitelist") or []) if str(x).strip()]
        if dwl:
            migrated.append({"id": "dom_migrate", "type": "domain", "action": "allow",
                             "enabled": True, "label": "领域白名单（迁移）", "values": dwl,
                             "allow_unknown": bool(cfg.get("allow_unknown_domain", True))})
        cfg["filter_rules"] = migrated
    out["filter_rules"] = _build_filter_rules(cfg.get("filter_rules"))
    if out.get("interval_minutes", 30) < 1:
        out["interval_minutes"] = 1
    if out.get("max_enqueue_per_run", 8) < 1:
        out["max_enqueue_per_run"] = 1
    # sources：空列表=全部可用源；否则仅保留合法源
    raw_sources = out.get("sources")
    if not isinstance(raw_sources, list):
        out["sources"] = []
    else:
        out["sources"] = [str(s).strip() for s in raw_sources if str(s).strip()]
    out["refresh_before_run"] = bool(cfg.get("refresh_before_run", True))
    out["target_platforms"] = [p for p in out.get("target_platforms", []) if p in HOTSPOT_PUBLISH_PLATFORMS]
    if not out["target_platforms"]:
        out["target_platforms"] = ["baijiahao"]
    # 各平台覆盖参数：仅保留合法平台，且字段完整
    raw_platforms = out.get("platforms")
    if not isinstance(raw_platforms, dict):
        raw_platforms = {}
    clean_platforms = {}
    for p in HOTSPOT_PUBLISH_PLATFORMS:
        base_ov = default_platform_overrides().get(p, {})
        src = raw_platforms.get(p) if isinstance(raw_platforms.get(p), dict) else {}
        ov = {}
        for k in PLATFORM_OVERRIDE_KEYS:
            if k == "enabled":
                ov[k] = bool(src.get(k, base_ov.get(k, True)))
            elif k == "min_heat":
                try:
                    ov[k] = max(0, int(src.get(k, base_ov.get(k, 0)) or 0))
                except Exception:
                    ov[k] = base_ov.get(k, 0)
            elif k == "max_enqueue_per_run":
                try:
                    ov[k] = max(1, int(src.get(k, base_ov.get(k, 1)) or 1))
                except Exception:
                    ov[k] = base_ov.get(k, 1)
            elif k == "risk_level":
                ov[k] = str(src.get(k) or base_ov.get(k) or "balanced")
            else:  # style_key
                ov[k] = str(src.get(k) or "")
        clean_platforms[p] = ov
    out["platforms"] = clean_platforms
    return out


def get_platform_params(cfg, platform):
    """合并全局缺省与某平台的覆盖参数，返回该平台实际生效的入队参数。"""
    overrides = (cfg.get("platforms") or {}).get(platform) or {}
    return {
        "enabled": bool(overrides.get("enabled", True)),
        "min_heat": int(overrides.get("min_heat", cfg.get("min_heat", 0)) or 0),
        "risk_level": overrides.get("risk_level") or cfg.get("risk_level") or DEFAULT_RISK_LEVEL,
        "style_key": overrides.get("style_key") or None,
        "max_enqueue_per_run": max(1, int(overrides.get("max_enqueue_per_run", cfg.get("max_enqueue_per_run", 8)) or 8)),
    }


def get_auto_enqueue_config():
    cfg = dict(DEFAULT_AUTO_ENQUEUE_CONFIG)
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key=?", (AUTO_ENQUEUE_CONFIG_KEY,)
            ).fetchone()
            if row:
                loaded = json.loads(row["value"])
                if isinstance(loaded, dict):
                    cfg.update(loaded)
    except Exception as exc:
        app_log("warn", "auto_enqueue.config_load_failed", error=str(exc))
    return sanitize_auto_enqueue_config(cfg)


def save_auto_enqueue_config(cfg):
    cfg = sanitize_auto_enqueue_config(cfg)
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value, updated_at) VALUES (?,?,datetime('now','localtime'))",
            (AUTO_ENQUEUE_CONFIG_KEY, json.dumps(cfg, ensure_ascii=False)),
        )
        conn.commit()
    app_log("info", "auto_enqueue.config_saved")
    return cfg


# ── 领域映射 ────────────────────────────────────────────────────────────────
def _domain_of_platform(platform):
    if not platform or not str(platform).startswith("newsnow:"):
        return None
    source_id = str(platform).split(":", 1)[1]
    src = _newsnow_source_map().get(source_id)
    return src.get("column") if src else None


# ── GLM 可发布性评估 ─────────────────────────────────────────────────────────
def _glm_assess_hotspot(hotspot):
    title = (hotspot.get("title") or "").strip()
    domain = _domain_of_platform(hotspot.get("platform")) or "综合"
    messages = [
        {"role": "system", "content": "你是一个中文内容选题助手，负责判断一个热点是否适合写成可发布的、客观中立的新闻点评文章。"},
        {"role": "user", "content": (
            "热点标题：%s\n领域：%s\n\n"
            "请判断该热点是否适合创作成可发布内容。排除以下类型：\n"
            "1) 纯广告/营销/带货/抽奖/直播推广；\n"
            "2) 信息量极低的八卦绯闻或个人隐私；\n"
            "3) 明显不实、无法核实或已是过时旧闻；\n"
            "4) 政治敏感、低俗或极易引发争议踩雷的内容。\n\n"
            "仅返回一个 JSON 对象，不要包含代码块标记：\n"
            '{"suitable": true 或 false, "reason": "不超过20字的简短理由", "suggested_platforms": ["baijiahao","toutiao_micro"]}'
        ) % (title, domain)},
    ]
    raw = call_glm_chat(messages, temperature=0.2, max_tokens=400, response_format={"type": "json_object"})
    obj = json.loads(raw)
    if not isinstance(obj, dict):
        raise ValueError("GLM 返回非对象")
    return obj


# ── 主流程 ───────────────────────────────────────────────────────────────────
def _upsert_newsnow_hotspot(item):
    """把一条 NewsNow 热榜数据 upsert 进 hotspots 表，返回其整数 id。

    以 (title, platform) 为唯一键：已存在则刷新热度/链接，不存在则插入。
    platform 写成 'newsnow:<source_id>'，与热点挖掘保持一致。
    """
    title = (item.get("title") or "").strip()
    if not title:
        return None
    platform = "newsnow:" + str(item.get("source_id") or "unknown")
    try:
        heat = int(item.get("heat_score") or 0)
    except Exception:
        heat = 0
    url = item.get("url") or ""
    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM hotspots WHERE title=? AND platform=? ORDER BY id DESC LIMIT 1",
            (title, platform),
        ).fetchone()
        if row:
            hid = row["id"]
            conn.execute(
                "UPDATE hotspots SET heat_score=?, url=?, fetched_at=datetime('now','localtime') WHERE id=?",
                (heat, url, hid),
            )
        else:
            cur = conn.execute(
                "INSERT INTO hotspots (title, platform, heat_score, url) VALUES (?,?,?,?)",
                (title, platform, heat, url),
            )
            hid = cur.lastrowid
        conn.commit()
    return hid


def _apply_filter_rules(title, domain, rules):
    """按统一的 filter_rules 判定是否排除。返回 (excluded: bool, reason: str)。"""
    for rule in rules:
        if not rule.get("enabled", True):
            continue
        rtype = rule.get("type")
        action = rule.get("action", "block")
        if rtype == "keyword":
            if action == "block":
                for kw in (rule.get("values") or []):
                    if kw and kw in title:
                        return True, "命中关键词黑名单：%s" % kw
        elif rtype == "domain":
            values = rule.get("values") or []
            if action == "allow":
                if domain in values:
                    continue
                # 不在白名单：未知领域视 allow_unknown 决定是否放行
                if domain is None and rule.get("allow_unknown", True):
                    continue
                return True, "领域不在白名单"
            elif action == "block":
                if domain in values:
                    return True, "命中领域黑名单：%s" % domain
        elif rtype == "political":
            try:
                assert_not_political_content(title, "自动入队热点标题")
            except Exception:
                return True, "政治敏感内容"
    return False, ""


def run_auto_enqueue(fetch_first=None):
    cfg = get_auto_enqueue_config()
    refresh = bool(cfg.get("refresh_before_run", True))
    if fetch_first is not None:
        refresh = bool(fetch_first)

    stats = {
        "total": 0, "enqueued": 0, "skipped_rule": 0, "skipped_dup": 0,
        "glm_rejected": 0, "glm_error": 0, "failed": 0, "details": [],
    }
    filter_rules = cfg.get("filter_rules") or []
    use_glm = bool(cfg.get("use_glm_check", True))
    glm_on_error = cfg.get("glm_on_error", "allow")
    target_platforms = [p for p in (cfg.get("target_platforms") or ["baijiahao"]) if p in HOTSPOT_PUBLISH_PLATFORMS]
    # 计算各平台实际生效参数，并统计启用平台集合
    platform_params = {p: get_platform_params(cfg, p) for p in target_platforms}
    active_platforms = [p for p in target_platforms if platform_params[p]["enabled"]]
    if not active_platforms:
        app_log("warn", "auto_enqueue.no_active_platform")
        return stats

    # ── 1) 从热榜数据源直接拉取 ──────────────────────────────────────────────
    sources = list(cfg.get("sources") or [])
    source_map = _newsnow_source_map()
    if not sources:
        sources = [s["id"] for s in source_map.values() if not s.get("disabled")]
    items = []
    for sid in sources:
        src = source_map.get(sid)
        if not src or src.get("disabled"):
            continue
        try:
            data = fetch_newsnow_hot_items(sid, limit=30, force=refresh, ttl=120)
            for it in (data.get("items") or []):
                it = dict(it)
                it["source_id"] = sid
                items.append(it)
            app_log("info", "auto_enqueue.source_fetched", source=sid, count=len(data.get("items") or []))
        except Exception as exc:
            app_log("warn", "auto_enqueue.source_failed", source=sid, error=str(exc))

    # ── 2) upsert 入 hotspots 表 + 非热度筛选 ─────────────────────────────────
    candidates = []
    for it in items:
        title = (it.get("title") or "").strip()
        if not title:
            continue
        stats["total"] += 1
        domain = _domain_of_platform("newsnow:" + str(it.get("source_id") or ""))
        excluded, _reason = _apply_filter_rules(title, domain, filter_rules)
        if excluded:
            stats["skipped_rule"] += 1
            continue
        hid = _upsert_newsnow_hotspot(it)
        if hid is None:
            stats["skipped_rule"] += 1
            continue
        candidates.append({"id": hid, "title": title, "platform": "newsnow:" + str(it.get("source_id") or "")})

    # GLM 评估（并发，受全局 GLM 信号量限流，仅评估一次）
    assessments = {}
    if use_glm and candidates:
        def _do_assess(h):
            try:
                return h["id"], _glm_assess_hotspot(h), None
            except Exception as exc:
                return h["id"], None, str(exc)
        with ThreadPoolExecutor(max_workers=4) as ex:
            futures = {ex.submit(_do_assess, h): h for h in candidates}
            for fut in futures:
                hid, obj, err = fut.result()
                assessments[hid] = (obj, err)

    # 逐平台：按各自 min_heat / risk_level / style_key / 上限 入队
    enqueued_count = {p: 0 for p in active_platforms}
    for h in candidates:
        hid = h["id"]
        title = (h.get("title") or "").strip()
        suitable = True
        reason = ""
        suggested = []
        if use_glm:
            obj, err = assessments.get(hid, (None, "missing"))
            if err is not None:
                stats["glm_error"] += 1
                if glm_on_error == "reject":
                    suitable = False
                    reason = "GLM评估失败"
                else:
                    suitable = True
                    reason = "GLM评估异常，按配置放行"
        else:
            suitable = bool(obj.get("suitable"))
            reason = str(obj.get("reason") or "")
            suggested = obj.get("suggested_platforms") or []
        if not suitable:
            stats["glm_rejected"] += 1
            stats["details"].append({"hotspot_id": hid, "title": title, "action": "rejected", "reason": reason})
            continue
        # 候选平台：若 GLM 推荐且属于启用平台则用推荐，否则用全部启用平台
        platforms = [p for p in suggested if p in active_platforms] or active_platforms
        for p in platforms:
            if enqueued_count[p] >= platform_params[p]["max_enqueue_per_run"]:
                continue
            pp = platform_params[p]
            res = enqueue_hotspot(hid, p, risk_level=pp["risk_level"], style_key=pp["style_key"] or None)
            if res.get("ok"):
                enqueued_count[p] += 1
                stats["enqueued"] += 1
                stats["details"].append({"hotspot_id": hid, "title": title, "platform": p, "action": "enqueued"})
            elif res.get("dup"):
                stats["skipped_dup"] += 1
            else:
                stats["failed"] += 1
                stats["details"].append({"hotspot_id": hid, "title": title, "platform": p, "action": "failed", "reason": res.get("reason")})

    app_log("info", "auto_enqueue.run_done",
            enqueued=stats["enqueued"], total=stats["total"], glm_rejected=stats["glm_rejected"])
    return stats


# ── 定时调度 ─────────────────────────────────────────────────────────────────
def _auto_enqueue_loop():
    while True:
        try:
            cfg = get_auto_enqueue_config()
            if cfg.get("enabled"):
                run_auto_enqueue()
        except Exception as exc:
            app_log("error", "auto_enqueue.loop_error", error=str(exc))
        try:
            interval = max(1, int(get_auto_enqueue_config().get("interval_minutes", 30)))
        except Exception:
            interval = 30
        time.sleep(interval * 60)


def start_auto_enqueue_scheduler():
    t = threading.Thread(target=_auto_enqueue_loop, daemon=True)
    t.start()
    app_log("info", "auto_enqueue.scheduler_started")


# ── 手动触发（异步 + 状态轮询） ─────────────────────────────────────────
# 前端点击“自动入队”后立即返回，后台线程执行；通过 /run/status 轮询进度。
MANUAL_RUN = {
    "running": False,
    "total": 0,
    "done": 0,
    "current": "",
    "result": None,
    "error": None,
}


def run_auto_enqueue_scoped(source_id, platforms):
    """按热点挖掘页所选源 + 所选平台，仅将该源标题入队到对应平台。
    仍应用配置中心的过滤规则（政治/关键词/领域）做安全拦截，但跳过全量抓取与 GLM。"""
    cfg = get_auto_enqueue_config()
    filter_rules = cfg.get("filter_rules") or []
    platforms = [p for p in (platforms or []) if p in HOTSPOT_PUBLISH_PLATFORMS]
    if not source_id:
        raise ValueError("未指定热榜源")
    if not platforms:
        raise ValueError("未指定目标平台")

    # 使用已缓存的热榜（用户在界面看到的就是这些标题），ttl 内不重复网络请求
    try:
        data = fetch_newsnow_hot_items(source_id, limit=50, force=False, ttl=120)
    except Exception as exc:
        raise RuntimeError("热榜抓取失败：%s" % exc)
    items = list(data.get("items") or [])
    total = len(items)

    MANUAL_RUN["running"] = True
    MANUAL_RUN["total"] = total
    MANUAL_RUN["done"] = 0
    MANUAL_RUN["current"] = ""
    MANUAL_RUN["result"] = None
    MANUAL_RUN["error"] = None

    stats = {"total": total, "enqueued": 0, "skipped_rule": 0, "skipped_dup": 0,
             "glm_rejected": 0, "glm_error": 0, "failed": 0, "details": []}
    for idx, it in enumerate(items, 1):
        title = (it.get("title") or "").strip()
        MANUAL_RUN["done"] = idx
        MANUAL_RUN["current"] = title
        if not title:
            continue
        domain = _domain_of_platform("newsnow:" + str(source_id))
        excluded, _reason = _apply_filter_rules(title, domain, filter_rules)
        if excluded:
            stats["skipped_rule"] += 1
            continue
        hid = _upsert_newsnow_hotspot(dict(it, source_id=source_id))
        if hid is None:
            stats["skipped_rule"] += 1
            continue
        for p in platforms:
            pp = get_platform_params(cfg, p)
            res = enqueue_hotspot(hid, p, risk_level=pp["risk_level"], style_key=pp["style_key"] or None)
            if res.get("ok"):
                stats["enqueued"] += 1
                stats["details"].append({"hotspot_id": hid, "title": title, "platform": p, "action": "enqueued"})
            elif res.get("dup"):
                stats["skipped_dup"] += 1
            else:
                stats["failed"] += 1
                stats["details"].append({"hotspot_id": hid, "title": title, "platform": p,
                                         "action": "failed", "reason": res.get("reason")})
    MANUAL_RUN["running"] = False
    MANUAL_RUN["current"] = ""
    MANUAL_RUN["result"] = stats
    return stats


def _manual_run_thread(source_id, platforms):
    try:
        run_auto_enqueue_scoped(source_id, platforms)
    except Exception as exc:
        MANUAL_RUN["error"] = str(exc)
    finally:
        MANUAL_RUN["running"] = False
        MANUAL_RUN["current"] = ""


# ── 路由 ─────────────────────────────────────────────────────────────────────
@app.route("/api/auto-enqueue/config", methods=["GET"])
def get_auto_enqueue_config_api():
    return jsonify({"config": get_auto_enqueue_config(), "domains": NEWSNOW_DOMAINS})


@app.route("/api/auto-enqueue/config", methods=["POST", "PUT"])
def save_auto_enqueue_config_api():
    data = request.get_json() or {}
    cfg = data.get("config") if isinstance(data.get("config"), dict) else data
    saved = save_auto_enqueue_config(cfg)
    return jsonify({"ok": True, "config": saved})


@app.route("/api/auto-enqueue/run", methods=["POST"])
def run_auto_enqueue_api():
    if MANUAL_RUN["running"]:
        return jsonify({"ok": False, "error": "已有自动入队任务运行中"}), 409
    data = request.get_json() or {}
    source_id = data.get("source_id")
    platforms = data.get("platforms") or []
    if not source_id or not platforms:
        return jsonify({"ok": False, "error": "请先在热点挖掘选择热榜源与目标平台"}), 400
    t = threading.Thread(target=_manual_run_thread, args=(source_id, platforms), daemon=True)
    t.start()
    return jsonify({"ok": True, "scoped": True})


@app.route("/api/auto-enqueue/run/status", methods=["GET"])
def auto_enqueue_run_status_api():
    return jsonify({
        "running": MANUAL_RUN["running"],
        "total": MANUAL_RUN["total"],
        "done": MANUAL_RUN["done"],
        "current": MANUAL_RUN["current"],
        "result": MANUAL_RUN["result"],
        "error": MANUAL_RUN["error"],
    })
