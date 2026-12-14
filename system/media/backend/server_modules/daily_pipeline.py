# -*- coding: utf-8 -*-
"""每日发帖流水线：热点 → 成稿存起来 → 到点统一发布。
Loaded by backend/server.py into the shared Flask runtime namespace.

和已有的「热点自动入队 + 队列 worker」的区别：
    队列 worker 是「生成完立刻发」，一条链路走到底；
    本模块把两件事拆开——白天滚动选题成稿，稿子存进 hotspot_publish_queue 挂
    status='drafted'（连同 articles 里的正文），到配置的时刻再一次性发出去。
    这样每天发什么在发之前是可见、可删、可改的。

复用（都在同一命名空间里，由 server.py exec 注入）：
    fetch_newsnow_hot_items / _upsert_newsnow_hotspot / _newsnow_source_map  抓热榜落库
    get_auto_enqueue_config / _apply_filter_rules / _domain_of_platform      过滤规则（沿用配置中心那一套）
    _glm_assess_hotspot                                                      选题是否适合发
    generate_hotspot_commentary + audit_article_before_publish               成稿与发布前自检
    run_hotspot_comment_publish(article_id=...)                              带稿发布（跳过重新生成）
    _lc_state                                                                发布前确认专用 Chrome 是登录态

状态机（沿用 hotspot_publish_queue.status，新增三个值）：
    drafting → drafted（稿已存好，等统一发布）→ running → success / failed
    discarded：人工「不要这篇、换一篇」作废掉的存稿。它不是失败（不计 failed_today），
               也不再进待发列表；但行还留着，所以那条热点不会被同一个平台重新挑中。
    队列 worker 只捞 queued/stopped，所以 drafted 的稿子不会被它抢去提前发。
"""

import datetime
import json
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor


# ══════════════════════════════════════════════════════════════════════════════
# 通知中枢挂钩（工作台 :58990 的 /api/notify/event）
# ══════════════════════════════════════════════════════════════════════════════
# 设计约束（踩过同类坑，别放宽）：
#   1. **必须绕代理** —— 本机进程的 urllib 会读环境变量里的 HTTP_PROXY，
#      127.0.0.1 会被劫持到一个没人监听的代理上，表现为「推送一直超时」。
#      所以这里用空 ProxyHandler 的 opener，绝不依赖环境。
#   2. **超时 3 秒 + 异常全吞** —— 这些调用挂在成稿/发布的收尾路径上，
#      飞书网络抖动或工作台没启动，都不能让发布流程跟着失败。
#   3. 只投递事件，**不判断该不该推** —— 限流/免打扰/去重全局只有一份，
#      在通知中枢里做（见 system/notify/hub.py）。
_DP_NOTIFY_URL = "http://127.0.0.1:58990/api/notify/event"
_DP_NOTIFY_TIMEOUT = 3.0
_dp_notify_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _dp_notify(event, template, data, title="", level="info", dedup_key="",
               image_path=""):
    """把一件事投给工作台通知中枢。返回 True/False，**永不抛异常**。

    ``image_path``（可选）：本地绝对路径。中枢会在卡片之后**另发一条图片消息**
    （见 hub._deliver）—— 目前只有「小红书登录过期」用它把二维码推给手机。
    """
    payload = {"app": "media", "event": event, "template": template,
               "level": level, "title": title or event,
               "data": data or {}, "dedup_key": dedup_key}
    if image_path:
        payload["image_path"] = image_path
    try:
        req = urllib.request.Request(
            _DP_NOTIFY_URL,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST")
        req.add_header("Content-Type", "application/json; charset=utf-8")
        with _dp_notify_opener.open(req, timeout=_DP_NOTIFY_TIMEOUT) as resp:
            resp.read()
        return True
    except Exception as exc:                                     # noqa: BLE001
        # event 已经作为第二个位置参数（app_log 的形参名就叫 event）传进去了，
        # 这里再用 event= 传会抛 "got multiple values for argument 'event'"，
        # 于是「通知失败」这件事本身也记不下来（线上一直只看到这条 TypeError）。
        app_log("warn", "daily_pipeline.notify_failed", notify_event=event,
                error=str(exc)[:160])
        return False


def _dp_notify_drafted(stats):
    """成稿收尾后，按平台各推一张「待发稿」审批卡片。

    数据直接用 stats["details"]（dp_draft_one 的返回值 + platform），
    不重新查库 —— 那几行刚写进去，现查一遍既慢又可能与这一轮不一致。
    """
    try:
        by_platform = {}
        for d in stats.get("details") or []:
            platform = d.get("platform")
            if not platform or not d.get("ok"):
                continue
            by_platform.setdefault(platform, []).append({
                "queue_id": d.get("queue_id"),
                "article_id": d.get("article_id"),   # 手机「看全文」要按它取正文
                "title": d.get("title"),
                "hotspot": d.get("hotspot_title"),
            })
        if not by_platform:
            return
        cfg = get_daily_pipeline_config()
        for platform, drafts in by_platform.items():
            label = hotspot_publish_platform_name(platform)
            task = dp_task_config(platform, cfg)
            # dedup_key 带上首篇 queue_id：同一轮重复触发只推一次，
            # 但「换稿」换出来的新稿（新 queue_id）会照常再推一张。
            _dp_notify("media.drafted", "media_drafted",
                       {"platform": platform, "platform_label": label,
                        "publish_at": task.get("publish_at"),
                        "drafts": drafts},
                       title="%s 待发稿 %d 篇" % (label, len(drafts)),
                       dedup_key="media.drafted:%s:%s" % (
                           platform, drafts[0].get("queue_id") or ""))
    except Exception as exc:                                     # noqa: BLE001
        app_log("warn", "daily_pipeline.notify_drafted_failed", error=str(exc)[:160])


def _dp_notify_published(stats):
    """发布收尾后推结果卡片；被登录态拦住时另推一条 error 级告警。"""
    try:
        if (stats.get("published") or stats.get("failed") or stats.get("deferred")
                or stats.get("skipped")):
            details = []
            for d in stats.get("details") or []:
                item = dict(d)
                platform = item.get("platform")
                if platform:
                    item["platform_label"] = hotspot_publish_platform_name(platform)
                details.append(item)
            at_text = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
            _dp_notify("media.published", "media_published",
                       {"published": stats.get("published"),
                        "failed": stats.get("failed"),
                        "deferred": stats.get("deferred"),
                        "skipped": stats.get("skipped"),
                        "details": details},
                       title="发布结果：成功 %s / 失败 %s"
                             % (stats.get("published", 0), stats.get("failed", 0)),
                       level="error" if stats.get("failed") else "info",
                       dedup_key="media.published:%s" % at_text)
        # 登录失效单独走一条 error 级：error 不受免打扰与限流拦截，
        # 这类事必须当场知道（不然就是「好几天没发出去，第二天才发现」）。
        skipped = stats.get("login_skipped") or []
        if skipped:
            labels = [hotspot_publish_platform_name(p) for p in skipped]
            reasons = [str(d.get("reason") or "")
                       for d in (stats.get("details") or [])
                       if d.get("action") == "skipped"]
            _dp_notify("media.login_required", "media_login_required",
                       {"platform_labels": labels,
                        "reason": "；".join(r for r in reasons if r)},
                       title="需要重新登录：%s" % "、".join(labels),
                       level="error",
                       # 10 分钟去重：发布循环每分钟重试一次，不去重会刷屏
                       dedup_key="media.login:%s" % ",".join(sorted(skipped)))
    except Exception as exc:                                     # noqa: BLE001
        app_log("warn", "daily_pipeline.notify_publish_failed", error=str(exc)[:160])

DP_MAX_REFRESH_SOURCES = 8   # 一轮最多刷几个热榜源：全刷一遍实测要 6 分钟，没必要
DP_MAX_ASSESS = 12           # 每批送几条给 LLM 评估（并发跑）
DP_MAX_ASSESS_TOTAL = 48     # 一轮最多评估多少条候选（分批问，问出合适的就停）
                             # 只评估一批就放弃的话，池子里剩下的热点等于白抓了，
                             # 当天的篇数会因为 LLM 一句「不适合」直接落空。
# LLM 否掉候选时给的理由里，出现这些词说明「这条热点本身有问题」（涉政/低俗/不实…），
# 而不是「只是不适合这个平台」。这类硬伤候选不进兜底池：硬写出来大概率被风控拦，白跑一整轮
# （实测：降级取偏好话题里的时政热点 → 写完被「命中涉政/时政」拦掉 → 一轮 LLM 全白费）。
DP_REJECT_HARD_WORDS = ("政治", "涉政", "时政", "敏感", "低俗", "隐私", "不实", "存疑", "夸大",
                        "审核", "违规", "争议", "擦边", "猎奇", "谣言", "证实", "风险", "避雷")
DP_FALLBACK_MIN_ASSESSED = 24  # 已评估到这个条数、又攒够了兜底候选，就不再把剩下的候选问一遍
DP_FALLBACK_MIN_SOFT = 3       # 兜底候选至少要攒几条，避免只有一条还刚好撞风控
DP_ASSESS_WORKERS = 6          # LLM 评估并发数（12 条一批，6 并发 = 2 轮跑完）
DP_MAX_FAILED_RETRY = 1      # 某个平台成稿/自检失败后，一轮里最多再换一条试。
                             # 不设更高：每次重试都要重走一遍选题评估（几十次 LLM 调用），
                             # 而失败多半是生成内容撞了风控，换一条是对的、连撞三次就该等下一轮了。

DP_MAX_SOURCES = 24          # 单个平台任务最多勾几个热榜源。勾 4 个「方向」预设合并后
                             # 大概 20 个源，留点余量；再多会让 LLM 评估更发散、
                             # 「这批都不适合这个平台」的概率明显上升。
DP_SOURCE_CURSOR = {"i": 0}  # 任务没显式选源时的轮转游标，见 _dp_refresh_hotspots
DP_SOURCE_REFRESH_TTL = 900  # 成稿前刷源吃 15 分钟缓存：滚动成稿没必要每轮全量拉

# 「方向」预设：把常见内容方向映射到一组热榜源，编辑弹窗里点一下就能勾好一整组。
# 只是快捷方式，不锁死——用户仍可以逐个源微调（写进任务的还是展开后的源列表）。
# 有意不放参考消息/卫星通讯社这类时政源：标题级风控会拦掉大部分，白占候选位。
DP_SOURCE_PRESETS = [
    {"id": "society", "label": "社会民生 · 生活日常",
     "sources": ["weibo", "baidu", "toutiao", "tieba", "thepaper", "ifeng", "tencent-hot", "douban"]},
    {"id": "emotion", "label": "情感职场 · 个人成长",
     "sources": ["zhihu", "xiaohongshu", "douban", "nowcoder", "weibo", "thepaper"]},
    {"id": "culture", "label": "文化历史 · 旅行美食",
     "sources": ["douban", "xiaohongshu", "bilibili", "bilibili-hot-video", "thepaper", "ifeng"]},
    {"id": "tech", "label": "科技资讯 · 数码 AI",
     "sources": ["ithome", "36kr", "solidot", "sspai", "coolapk", "aihot", "juejin", "v2ex"]},
    {"id": "fun", "label": "娱乐 · 影视综艺",
     "sources": ["weibo", "douyin", "kuaishou", "qqvideo-tv-hotsearch", "iqiyi-hot-ranklist", "bilibili-hot-video"]},
    {"id": "finance", "label": "财经 · 市场行情",
     "sources": ["cls-hot", "wallstreetcn-hot", "xueqiu-hotstock", "gelonghui", "jin10", "mktnews-flash"]},
    {"id": "sports", "label": "体育 · 赛事",
     "sources": ["dongqiudi", "hupu", "tencent"]},
    {"id": "global", "label": "国际 · 海外科技圈",
     "sources": ["googletrends", "reddit-popular", "linkedin", "hackernews", "producthunt", "steam"]},
]


DAILY_PIPELINE_CONFIG_KEY = "daily_pipeline_config"
DAILY_PIPELINE_STATE_KEY = "daily_pipeline_state"

DEFAULT_DAILY_PIPELINE_CONFIG = {
    "enabled": False,            # 派生值：任一平台任务开着就是 True（保留给老代码/日志看）
    "platforms": ["baijiahao"],  # 派生值：开着的平台列表
    "daily_count": 1,            # 以下这些是「新任务的默认值」，每个平台任务可以各自覆盖
    "draft_interval_minutes": 60,  # 成稿间隔；攒够当天篇数就空转
    "publish_at": "20:00",       # 每天统一发布时刻（本机时间）
    "min_heat": 0,               # 热度门槛，0=不限
    "sources": [],               # 热榜源白名单（newsnow 源 id）；空=不限制，按全局轮转取源
    "use_glm_check": True,       # 用 LLM 判断这个热点适不适合这个平台
    "risk_level": "balanced",
    "style_key": "",             # 空=用该平台的默认风格预设
    "refresh_before_draft": True,  # 成稿前先刷一遍热榜
    # LLM 把所有候选都否掉时，仍按偏好/热度降级取一条成稿：
    # 「筛掉热点」不该让当天篇数落空，成稿后的发布前自检还会再拦一道
    "fallback_rejected": True,
    "tasks": {},                 # {platform: 上面那一整套字段}，一个平台就是一个独立定时任务
    # 全局行为（不分平台）：发布时发现登录失效，就自动拉起登录页等扫码，扫完接着发。
    # 定时任务大多在没人看着的时候跑，「提示未登录」等于当天白跑，用户第二天才发现。
    "login_popup": True,
    "login_wait_seconds": 180,   # 等扫码的上限（秒），超时就照旧跳过、稿子留着下次发
}

# 每个平台任务可独立配置的字段
DP_TASK_FIELDS = ("enabled", "daily_count", "publish_at", "draft_interval_minutes",
                  "min_heat", "use_glm_check", "risk_level", "style_key", "refresh_before_draft",
                  "preferred_topics", "fallback_rejected", "sources")

# 偏好话题最多记多少条：编辑弹窗里的卡片就几十条，够用且防止配置膨胀
DP_MAX_PREFERRED = 30

# 「主题词」型偏好（用户在选题中心自己敲的、热点池里没有同名条目的）靠 token 沾边命中；
# 主题词被命中的 token 比例达到这个值才算相关。设高一点，避免「秋季养生」把「秋季旅游」也挑进来。
DP_PREF_FUZZY_MIN = 0.6


def _dp_sanitize_topics(raw):
    """把偏好话题收敛成 [{id, title}]，脏数据直接丢。"""
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw[:DP_MAX_PREFERRED]:
        if isinstance(item, dict):
            hid = item.get("id")
            title = str(item.get("title") or "").strip()
        else:
            hid, title = None, str(item or "").strip()
        if not title:
            continue
        try:
            hid = int(hid) if hid is not None else None
        except Exception:
            hid = None
        out.append({"id": hid, "title": title[:200]})
    return out


def _dp_resolve_source_id(sid, source_map=None):
    """把热榜源 id 规范化，返回 (id, source_meta)；无效返回 (None, None)。

    NewsNow 的源清单里有一批「占位源」：bilibili、36kr、v2ex、weixin 这些的
    redirect 字段指向真正的取数源（bilibili → bilibili-hot-search）。
    配置和预设里两种写法都可能出现，统一跟一跳落到真正能取数的那个源上。
    """
    try:
        smap = source_map if source_map is not None else _newsnow_source_map()
    except Exception:
        return None, None
    sid = str(sid or "").strip()
    if sid.startswith("newsnow:"):      # 容忍前端把 platform 写法传进来
        sid = sid.split(":", 1)[1]
    src = smap.get(sid)
    if src and src.get("redirect"):
        sid = str(src["redirect"])
        src = smap.get(sid)
    if not src or src.get("disabled") or src.get("redirect"):
        return None, None
    return sid, src


def _dp_sanitize_sources(raw):
    """把热榜源白名单收敛成 [newsnow 源 id]。

    只留当前真实可取的源：配置里存的是字符串 id，而源清单是远端拉下来的，
    隔一段时间就会变，脏 id 直接丢掉比留着报错好。
    """
    if isinstance(raw, str):
        raw = [s.strip() for s in raw.split(",")]
    if not isinstance(raw, list):
        return []
    try:
        smap = _newsnow_source_map()
    except Exception as exc:
        app_log("warn", "daily_pipeline.source_map_failed", error=str(exc))
        return []
    out = []
    for item in raw:
        sid, _src = _dp_resolve_source_id(item, smap)
        if not sid or sid in out:
            continue
        out.append(sid)
        if len(out) >= DP_MAX_SOURCES:
            break
    return out


def _dp_source_labels(sources):
    """源 id 列表 → 给人看的名字（进度条/跳过原因里说清「只在哪几个源里找」）。"""
    try:
        smap = _newsnow_source_map()
    except Exception:
        smap = {}
    out = []
    for sid in (sources or []):
        src = smap.get(str(sid)) or {}
        out.append(str(src.get("name") or sid))
    return out


def _dp_sanitize_task(raw, base):
    """收敛单个平台任务的配置，缺的字段用 base（全局默认）兜。"""
    task = dict(raw) if isinstance(raw, dict) else {}
    out = {"enabled": bool(task.get("enabled", False))}
    try:
        out["daily_count"] = max(1, min(20, int(task.get("daily_count", base["daily_count"]))))
    except Exception:
        out["daily_count"] = base["daily_count"]
    try:
        out["draft_interval_minutes"] = max(5, int(task.get("draft_interval_minutes", base["draft_interval_minutes"])))
    except Exception:
        out["draft_interval_minutes"] = base["draft_interval_minutes"]
    out["publish_at"] = _dp_norm_time(task.get("publish_at", base["publish_at"]))
    try:
        out["min_heat"] = max(0, int(task.get("min_heat", base["min_heat"]) or 0))
    except Exception:
        out["min_heat"] = base["min_heat"]
    out["use_glm_check"] = bool(task.get("use_glm_check", base["use_glm_check"]))
    out["risk_level"] = str(task.get("risk_level") or base["risk_level"])
    out["style_key"] = str(task.get("style_key") or "")
    out["refresh_before_draft"] = bool(task.get("refresh_before_draft", base["refresh_before_draft"]))
    out["fallback_rejected"] = bool(task.get("fallback_rejected", base.get("fallback_rejected", True)))
    # 任务里没写过 sources（老配置）就继承全局默认；写过就用它自己的，哪怕是空列表
    # （空列表 = 这个平台不限制源，跟着全局轮转走）
    out["sources"] = _dp_sanitize_sources(task["sources"] if "sources" in task else base.get("sources"))
    out["preferred_topics"] = _dp_sanitize_topics(task.get("preferred_topics"))
    return out


def sanitize_daily_pipeline_config(cfg):
    """收敛配置。

    每个平台一个独立定时任务（各自开关/篇数/发布时刻/间隔），顶层那几个同名字段
    退化成「新任务的默认值」，`enabled` / `platforms` 变成派生值，老代码继续能用。
    """
    cfg = dict(cfg) if isinstance(cfg, dict) else {}
    base = {}
    try:
        base["daily_count"] = max(1, min(20, int(cfg.get("daily_count", 1))))
    except Exception:
        base["daily_count"] = 1
    try:
        base["draft_interval_minutes"] = max(5, int(cfg.get("draft_interval_minutes", 60)))
    except Exception:
        base["draft_interval_minutes"] = 60
    base["publish_at"] = _dp_norm_time(cfg.get("publish_at"))
    try:
        base["min_heat"] = max(0, int(cfg.get("min_heat", 0) or 0))
    except Exception:
        base["min_heat"] = 0
    base["use_glm_check"] = bool(cfg.get("use_glm_check", True))
    base["risk_level"] = str(cfg.get("risk_level") or DEFAULT_RISK_LEVEL)
    base["style_key"] = str(cfg.get("style_key") or "")
    base["refresh_before_draft"] = bool(cfg.get("refresh_before_draft", True))
    base["fallback_rejected"] = bool(cfg.get("fallback_rejected", True))
    base["sources"] = _dp_sanitize_sources(cfg.get("sources"))

    tasks_raw = cfg.get("tasks") if isinstance(cfg.get("tasks"), dict) else None
    legacy_platforms = cfg.get("platforms") if isinstance(cfg.get("platforms"), list) else []
    legacy_enabled = bool(cfg.get("enabled", False))
    tasks = {}
    for platform in HOTSPOT_PUBLISH_PLATFORMS:
        if tasks_raw is None:
            # 老配置迁移：原来是「一个总开关 + 平台多选」，拆成每平台一个任务
            raw = dict(base, enabled=legacy_enabled and platform in legacy_platforms)
        else:
            raw = tasks_raw.get(platform)
        tasks[platform] = _dp_sanitize_task(raw, base)

    out = dict(base)
    out["tasks"] = tasks
    out["platforms"] = [p for p in HOTSPOT_PUBLISH_PLATFORMS if tasks[p]["enabled"]]
    out["enabled"] = any(t["enabled"] for t in tasks.values())
    # 登录失效时自动拉起扫码 —— 全局行为，跟着所有平台任务走，不放进 DP_TASK_FIELDS
    out["login_popup"] = bool(cfg.get("login_popup", True))
    try:
        out["login_wait_seconds"] = max(30, min(900, int(cfg.get("login_wait_seconds", 180))))
    except Exception:
        out["login_wait_seconds"] = 180
    return out


def dp_task_config(platform, cfg=None):
    """取某平台任务的有效配置（不存在就按默认值返回一个关着的任务）。"""
    cfg = cfg or get_daily_pipeline_config()
    task = (cfg.get("tasks") or {}).get(platform)
    if not task:
        task = _dp_sanitize_task(None, cfg)
    out = dict(task, platform=platform,
               platform_label=hotspot_publish_platform_name(platform))
    # 给前端用的可读源名（任务行上显示「限定源 3 个：微博、知乎…」）
    out["source_labels"] = _dp_source_labels(out.get("sources"))
    return out



def _dp_norm_time(raw):
    """把 publish_at 收敛成 HH:MM，垃圾输入回落到默认值。"""
    txt = str(raw or "").strip()
    parts = txt.split(":")
    if len(parts) == 2:
        try:
            h = max(0, min(23, int(parts[0])))
            m = max(0, min(59, int(parts[1])))
            return "%02d:%02d" % (h, m)
        except Exception:
            pass
    return DEFAULT_DAILY_PIPELINE_CONFIG["publish_at"]


def _dp_read_setting(key, default):
    try:
        with get_db() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
        if row:
            loaded = json.loads(row["value"])
            if isinstance(loaded, dict):
                return loaded
    except Exception as exc:
        app_log("warn", "daily_pipeline.setting_load_failed", key=key, error=str(exc))
    return dict(default)


def _dp_write_setting(key, value):
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value, updated_at) VALUES (?,?,datetime('now','localtime'))",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        conn.commit()


# ── 今日选题方向：选题中心提前给某平台当天的定时成稿定方向，或直接指定预生成内容 ──
# 取一次即消费（标记 used），当天剩下的篇数回落到正常热点挑选。
DAILY_DIRECTION_KEY = "daily_pipeline_direction"


def dp_get_daily_directions():
    data = _dp_read_setting(DAILY_DIRECTION_KEY, {})
    return data if isinstance(data, dict) else {}


def dp_set_daily_direction(platform, category="", sub="", pregen=None):
    entry = {
        "date": _dp_today(),
        "category": str(category or "").strip(),
        "sub": str(sub or "").strip(),
        "pregen": pregen if isinstance(pregen, dict) else None,
        "used": False,
        "set_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    entry["topic"] = " · ".join([x for x in (entry["category"], entry["sub"]) if x])
    data = dp_get_daily_directions()
    data[platform] = entry
    _dp_write_setting(DAILY_DIRECTION_KEY, data)
    app_log("info", "daily_pipeline.direction_set", platform=platform,
            topic=entry["topic"], pregen=bool(pregen))
    return entry


def dp_pop_daily_direction(platform):
    """成稿时取走当天的方向：命中返回 {"topic", "pregen"} 并标记 used；没有/已用/过期返回 None。"""
    data = dp_get_daily_directions()
    entry = data.get(platform)
    if not isinstance(entry, dict) or entry.get("date") != _dp_today() or entry.get("used"):
        return None
    pregen = entry.get("pregen") if isinstance(entry.get("pregen"), dict) else None
    topic = str(entry.get("topic") or "").strip()
    if not topic and not (pregen and str(pregen.get("content") or "").strip()):
        return None
    entry["used"] = True
    data[platform] = entry
    try:
        _dp_write_setting(DAILY_DIRECTION_KEY, data)
    except Exception as exc:
        app_log("warn", "daily_pipeline.direction_consume_failed", platform=platform, error=str(exc))
    app_log("info", "daily_pipeline.direction_consumed", platform=platform,
            topic=topic, pregen=bool(pregen))
    return {"topic": topic or str((pregen or {}).get("title") or ""), "pregen": pregen}


def get_daily_pipeline_config():
    cfg = dict(DEFAULT_DAILY_PIPELINE_CONFIG)
    cfg.update(_dp_read_setting(DAILY_PIPELINE_CONFIG_KEY, {}))
    return sanitize_daily_pipeline_config(cfg)


def save_daily_pipeline_config(cfg):
    cfg = sanitize_daily_pipeline_config(cfg)
    _dp_write_setting(DAILY_PIPELINE_CONFIG_KEY, cfg)
    app_log("info", "daily_pipeline.config_saved", enabled=cfg["enabled"], publish_at=cfg["publish_at"])
    return cfg


def get_daily_pipeline_state():
    """读发布状态。

    说明:
        `last_publish_date` 是老的全局单值去重键：四个平台只要跑过一轮就整体标记「当天已发」，
        某个平台因为没登录被 skip 时当天不会再重试，那批存稿只能压到第二天。
        现在按平台记 `last_publish_date_by_platform`，老字段保留只为兼容旧数据（首轮迁移用）。
    """
    state = _dp_read_setting(DAILY_PIPELINE_STATE_KEY,
                             {"last_publish_date": "", "last_publish_result": None,
                              "last_publish_date_by_platform": {}})
    if not isinstance(state.get("last_publish_date_by_platform"), dict):
        state["last_publish_date_by_platform"] = {}
    return state


def _dp_today():
    return datetime.datetime.now().strftime("%Y-%m-%d")


# ── 今日进度 ─────────────────────────────────────────────────────────────────
def dp_platform_progress(platform):
    """某平台今天的进度：已存稿待发 / 今天已发成功 / 今天失败。"""
    today = _dp_today()
    with get_db() as conn:
        drafted = conn.execute(
            "SELECT COUNT(*) AS c FROM hotspot_publish_queue "
            "WHERE target_platform=? AND status='drafted'", (platform,)
        ).fetchone()["c"]
        published = conn.execute(
            "SELECT COUNT(*) AS c FROM hotspot_publish_queue "
            "WHERE target_platform=? AND status='success' AND date(finished_at)=?",
            (platform, today)
        ).fetchone()["c"]
        failed = conn.execute(
            "SELECT COUNT(*) AS c FROM hotspot_publish_queue "
            "WHERE target_platform=? AND status='failed' AND date(finished_at)=?",
            (platform, today)
        ).fetchone()["c"]
        drafted_today = conn.execute(
            "SELECT COUNT(*) AS c FROM hotspot_publish_queue "
            "WHERE target_platform=? AND date(created_at)=? AND status IN ('drafted','running','success')",
            (platform, today)
        ).fetchone()["c"]
    return {
        "platform": platform,
        "platform_label": hotspot_publish_platform_name(platform),
        "drafted": drafted,               # 当前存着的待发稿（可能含往日结余）
        "drafted_today": drafted_today,   # 今天产出的稿（含已发的），用来判断还要不要再写
        "published_today": published,
        "failed_today": failed,
    }


def dp_drafted_rows(platform=None):
    """当前待发布的稿子清单，给界面展示用。"""
    sql = ("SELECT q.id, q.hotspot_id, q.target_platform, q.article_id, q.style_key, q.risk_level,"
           " q.created_at, q.finished_at, h.title AS hotspot_title, h.heat_score AS heat_score,"
           " a.title AS article_title, LENGTH(a.content) AS content_len"
           " FROM hotspot_publish_queue q"
           " LEFT JOIN hotspots h ON q.hotspot_id=h.id"
           " LEFT JOIN articles a ON q.article_id=a.id"
           " WHERE q.status='drafted'")
    args = []
    if platform:
        sql += " AND q.target_platform=?"
        args.append(platform)
    # 排序：风格中心「入队」的稿子优先发（result_json 里 source=style_history），
    # 其余按入队先后 FIFO。否则当天已有存稿时，手动入队那篇永远排在后面发不出去。
    sql += (" ORDER BY CASE WHEN q.result_json LIKE '%\"source\": \"style_history\"%'"
            " THEN 0 ELSE 1 END, q.id ASC")
    with get_db() as conn:
        rows = conn.execute(sql, args).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["target_platform_label"] = hotspot_publish_platform_name(item.get("target_platform"))
        out.append(item)
    return out


def dp_history_rows(platform, limit=30):
    """某平台的发布历史：把队列里这个平台的所有稿子按时间倒序列出来。

    和 dp_drafted_rows 的区别：那边只看 status='drafted'（待发清单），
    这边把已成稿 / 已发布 / 失败 / 已作废**全都要**——用户点下钻是想知道
    「这篇后来发出去了没、为什么没发」，只要待发的就答不上这个问题。
    ORDER BY id DESC 是因为 id 自增即时间序，比按 created_at 排序更稳（同一秒成多篇时不分先后）。
    """
    try:
        limit = max(1, min(int(limit or 30), 200))
    except Exception:
        limit = 30
    sql = ("SELECT q.id, q.hotspot_id, q.target_platform, q.article_id, q.style_key, q.risk_level,"
           " q.status, q.error_msg, q.created_at, q.finished_at,"
           " h.title AS hotspot_title, h.heat_score AS heat_score,"
           " a.title AS article_title, LENGTH(a.content) AS content_len"
           " FROM hotspot_publish_queue q"
           " LEFT JOIN hotspots h ON q.hotspot_id=h.id"
           " LEFT JOIN articles a ON q.article_id=a.id"
           " WHERE q.target_platform=?"
           " ORDER BY q.id DESC LIMIT ?")
    with get_db() as conn:
        rows = conn.execute(sql, (platform, limit)).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["target_platform_label"] = hotspot_publish_platform_name(item.get("target_platform"))
        out.append(item)
    return out


def _dp_discard_drafted(platforms, reason="手动换稿，已作废"):
    """把这些平台当前的待发存稿作废掉（status='discarded'），返回作废明细。

    场景：用户看了今天发出去的主题不满意，点「立刻成稿」想换一篇。
    光再成一篇是不够的——待发队列是先进先出，旧稿还在的话下一轮发布的还是它。
    所以换稿必须先把旧稿作废。行保留（不删）有两个原因：那条热点不会再被同一个
    平台挑中（不然换一篇可能又换回同一题材），以及历史里还能查到这篇曾经成过。
    """
    out = []
    for platform in (platforms or []):
        with get_db() as conn:
            rows = conn.execute(
                "SELECT id FROM hotspot_publish_queue"
                " WHERE target_platform=? AND status='drafted' ORDER BY id", (platform,)
            ).fetchall()
        for row in rows:
            mark_hotspot_queue_status(row["id"], "discarded", error_msg=reason, finished=True)
            out.append({"platform": platform, "queue_id": row["id"], "action": "discarded",
                        "reason": reason})
            app_log("info", "daily_pipeline.draft_discarded", platform=platform,
                    queue_id=row["id"], reason=reason)
    return out


def discard_drafted_row(queue_id, reason="手动作废"):
    """作废单篇待发存稿（界面上「作废」按钮走这条）。返回 True 表示确实作废了。"""
    try:
        queue_id = int(queue_id)
    except Exception:
        return False
    with get_db() as conn:
        row = conn.execute("SELECT id, target_platform, status FROM hotspot_publish_queue"
                           " WHERE id=?", (queue_id,)).fetchone()
    if not row or row["status"] != "drafted":
        return False
    mark_hotspot_queue_status(queue_id, "discarded", error_msg=reason, finished=True)
    app_log("info", "daily_pipeline.draft_discarded", platform=row["target_platform"],
            queue_id=queue_id, reason=reason)
    return True


# ── 选题 ─────────────────────────────────────────────────────────────────────
def _dp_refresh_hotspots(sources=None, force=False, limit_sources=None):
    """刷新热榜并落库，返回落库条数。

    参数:
        sources: 显式要刷的源 id 列表。给了就只刷这些源（平台任务自己选了源时走这条）；
                 None 走「全局默认源 / 轮转」。
        force:   True 时绕过 15 分钟缓存和失败熔断（用户显式要求刷新）。
        limit_sources: 最多刷几个源。默认按两种情况取不同上限——显式选源时按
                 DP_MAX_SOURCES（用户自己挑的就得都刷到，否则「勾了源却挑不到」）；
                 轮转时才压到 DP_MAX_REFRESH_SOURCES（全量 force 刷一遍要 6 分钟）。

    事故背景: 原来固定取「全部启用源按 (栏目, 名称, id) 排序后的前 8 个」，
    'Freebuf' 的 F 排在所有中文名前面，于是每个平台每天的候选都来自
    FreeBuf/头条/凤凰/哔哩哔哩/小红书 这几个源——微信公众号那一列全是 FreeBuf
    的安全稿就是这么来的。现在没有显式选源时按 DP_SOURCE_CURSOR 往后轮转，
    一轮换一批，库里自然多样。
    """
    started = time.time()
    ae = get_auto_enqueue_config()
    source_map = _newsnow_source_map()
    explicit = sources is not None
    cap = int(limit_sources or (DP_MAX_SOURCES if explicit else DP_MAX_REFRESH_SOURCES))
    if explicit:
        # 显式选源：全都刷（上游已限 DP_MAX_SOURCES 个），force 时绕过缓存
        picked = [s for s in sources if s in source_map and not source_map[s].get("disabled")]
        picked = picked[:max(1, cap)]
    else:
        picked = [s for s in (ae.get("sources") or []) if s in source_map]
        if picked:
            picked = picked[:cap]
        else:
            # 轮转只用真正取数的源：redirect 占位项（bilibili/36kr…）多半会 500，
            # 占了轮转名额还拿不到数据
            all_ids = [s["id"] for s in _load_newsnow_sources()
                       if not s.get("disabled") and not s.get("redirect")]
            if not all_ids:
                return 0
            start = DP_SOURCE_CURSOR["i"] % len(all_ids)
            picked = (all_ids + all_ids)[start:start + cap]
            DP_SOURCE_CURSOR["i"] = (start + cap) % len(all_ids)
    if not picked:
        return 0
    got = 0
    for sid in picked:
        try:
            data = fetch_newsnow_hot_items(sid, limit=30,
                                           force=bool(force),
                                           ttl=DP_SOURCE_REFRESH_TTL)
        except Exception as exc:
            app_log("warn", "daily_pipeline.source_failed", source=sid, error=str(exc))
            continue
        for it in (data.get("items") or []):
            if _upsert_newsnow_hotspot(dict(it, source_id=sid)):
                got += 1
    app_log("info", "daily_pipeline.hotspots_refreshed", sources=len(picked), items=got,
            explicit=explicit, force=bool(force), elapsed=round(time.time() - started, 2))
    return got


def dp_pick_hotspot(platform, cfg):
    """挑一个还没用过、过得了过滤规则、（可选）LLM 认为适合该平台的热点。

    返回 (hotspot_dict, reason)。挑不到时 hotspot 为 None，reason 说明原因。

    筛选不能把当天的篇数筛没了，所以这条路要走得够远：
      1. 规则过滤后的候选分批送 LLM（每批 DP_MAX_ASSESS 条并发问），一批全否就接着问下一批，
         最多问 DP_MAX_ASSESS_TOTAL 条——只问一批就收工的话，池子里剩下的热点等于白抓；
      2. 全都问完还是没合适的，只要任务开着 fallback_rejected，就按「偏好优先、其次热度最高」
         降级取第一条先成稿，成稿后的发布前自检还会再拦一道。
    """
    ae = get_auto_enqueue_config()
    rules = ae.get("filter_rules") or []
    min_heat = int(cfg.get("min_heat") or 0)
    # 平台任务勾了热榜源就只在这些源里选题——「微信公众号怎么全是 FreeBuf 安全稿」
    # 就是因为候选池被全局前 8 个源占满了，勾了源以后候选只来自自己选的源。
    task_sources = [s for s in (cfg.get("sources") or []) if s]
    # 只看最近一天抓到的热点，避免拿几天前的旧闻来写
    sql = ("SELECT h.* FROM hotspots h"
           " WHERE COALESCE(h.heat_score,0) >= ?"
           "   AND datetime(h.fetched_at) >= datetime('now','localtime','-1 day')"
           "   AND NOT EXISTS ("
           "        SELECT 1 FROM hotspot_publish_queue q"
           "         LEFT JOIN hotspots hq ON hq.id = q.hotspot_id"
           "         WHERE q.target_platform = ?"
           "           AND (q.hotspot_id = h.id"
           "                OR (hq.title IS NOT NULL AND TRIM(hq.title) = TRIM(h.title))))")
    params = [min_heat, platform]
    if task_sources:
        sql += "   AND h.platform IN (%s)" % ",".join("?" * len(task_sources))
        params.extend(["newsnow:%s" % s for s in task_sources])
    sql += (" ORDER BY COALESCE(h.heat_score,0) DESC, h.id DESC"
            # 要够 DP_MAX_PREFERRED + DP_MAX_ASSESS_TOTAL 用，别让候选在 SQL 层就被截掉
            " LIMIT 120")
    with get_db() as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()
    if not rows:
        if task_sources:
            return None, ("已勾选的 %d 个热榜源近 24 小时没有可用热点"
                          "（热度门槛 %d、且该平台没用过）：%s"
                          % (len(task_sources), min_heat,
                             "、".join(_dp_source_labels(task_sources))))
        return None, "没有满足条件的新热点（热度门槛 %d、近 24 小时内、且该平台没用过）" % min_heat

    # 用户在编辑弹窗里勾过 / 在选题中心加了偏好话题：只提优先级，安全检查（规则/LLM）照走。
    # 命中分两级：
    #   ① 精确 —— id 相同或标题与某热点完全一致（勾选热点走这条）
    #   ② 主题词 —— 用户自己敲的主题（热点池里没有同名条目）只能当关键词用：切 token 去
    #      匹配候选标题，够沾边也算命中。原来只认「完全相等」，导致自定义主题存进去也
    #      永远选不中，用户看到的是「选了没反应」。
    prefs = cfg.get("preferred_topics") or []
    pref_token_list = []
    for _i, _p in enumerate(prefs):
        _ptitle = (_p.get("title") if isinstance(_p, dict) else str(_p or "")).strip()
        _toks = _match_tokens(_ptitle) if _ptitle else set()
        if _toks:
            # _match_tokens 由 value_analysis.py 提供（server_modules 共享同一 globals）
            pref_token_list.append((_i, _toks))

    def _pref_hit(hotspot):
        """返回 (偏好序号, 是否精确, 相关度)；没命中 → (-1, False, 0.0)。"""
        hid, title = hotspot.get("id"), (hotspot.get("title") or "").strip()
        for i, p in enumerate(prefs):
            try:
                pid = int(p.get("id")) if isinstance(p, dict) and p.get("id") is not None else None
            except Exception:
                pid = None
            ptitle = (p.get("title") if isinstance(p, dict) else str(p or "")).strip()
            if (pid is not None and hid is not None and pid == int(hid)) or (ptitle and ptitle == title):
                return i, True, 1.0
        ttitle = _match_tokens(title)
        if not ttitle:
            return -1, False, 0.0
        best_i, best_score = -1, 0.0
        for i, toks in pref_token_list:
            score = len(toks & ttitle) / float(len(toks))
            if score >= DP_PREF_FUZZY_MIN and score > best_score:
                best_i, best_score = i, score
        return best_i, False, best_score

    def _pref_label(h):
        """给界面/日志看的命中说明。"""
        if "_pref_rank" not in h:
            return "热度优先命中"
        return "命中偏好话题" if h.get("_pref_exact") else "命中偏好主题"

    # 先过本地规则（不花钱不耗时）。偏好话题优先排前且不受条数上限截断
    # （用户自己挑的，别因为热度排名靠后被漏掉），其余按热度顺序留前 DP_MAX_ASSESS_TOTAL 条
    preferred, others = [], []
    ruled_out = 0
    risk_out = 0
    for row in rows:
        hotspot = row_to_dict(row)
        title = (hotspot.get("title") or "").strip()
        if not title:
            continue
        excluded, _why = _apply_filter_rules(title, _domain_of_platform(hotspot.get("platform")), rules)
        if excluded:
            ruled_out += 1
            continue
        # 涉政/时政这类 block 级题材，成稿时必被风控硬拦（实测：LLM 全否→兜底取一条→写完被拦→白跑一整轮）。
        # 这里按标题先筛掉，既不占候选位，也不让 LLM 白评估。
        try:
            blocked = [t for t in detect_risk_terms({"title": title}) if t.get("level") == "block"]
        except Exception as exc:
            app_log("warn", "daily_pipeline.risk_prescreen_failed", error=str(exc))
            blocked = []
        if blocked:
            risk_out += 1
            app_log("info", "daily_pipeline.risk_prescreened", hotspot_id=hotspot.get("id"),
                    title=title[:60], terms=",".join(str(t.get("term")) for t in blocked[:5]))
            continue
        rank, exact, score = _pref_hit(hotspot) if prefs else (-1, False, 0.0)
        if rank >= 0:
            hotspot["_pref_rank"] = rank
            hotspot["_pref_exact"] = exact
            hotspot["_pref_score"] = score
            preferred.append(hotspot)
            if len(preferred) >= DP_MAX_PREFERRED:
                break
        else:
            others.append(hotspot)
            if len(others) >= DP_MAX_ASSESS_TOTAL:
                break
    # 精确命中优先于「主题词沾边」；同类内按偏好列表顺序（= 用户勾选/添加的先后）
    preferred.sort(key=lambda h: (0 if h.get("_pref_exact") else 1, h.get("_pref_rank", 0)))
    candidates = preferred + others
    scope_tip = ("（候选只在勾选的源里找：%s）" % "、".join(_dp_source_labels(task_sources))
                 if task_sources else "")
    if not candidates:
        return None, "近 24 小时的候选全被过滤：过滤规则 %d 条、涉政等硬拦题材 %d 条%s" \
                     % (ruled_out, risk_out, scope_tip)
    if not bool(cfg.get("use_glm_check", True)):
        top = candidates[0]
        return top, _pref_label(top)

    pool = candidates[:DP_MAX_ASSESS_TOTAL]
    platform_label = hotspot_publish_platform_name(platform)

    # LLM 评估并发跑：串行时一批 12 条要好几分钟
    def _assess(h):
        try:
            return h["id"], _glm_assess_hotspot(h), None
        except Exception as exc:
            return h["id"], None, str(exc)

    rejected = 0
    # 被 LLM 否掉、但理由里没有硬伤词的候选：真的只是「不适合这个平台」，
    # 兜底成稿时优先用这些，比硬取涉政/低俗类靠谱得多
    soft_rejected = []
    batches = max(1, (len(pool) + DP_MAX_ASSESS - 1) // DP_MAX_ASSESS)
    for bi in range(batches):
        batch = pool[bi * DP_MAX_ASSESS:(bi + 1) * DP_MAX_ASSESS]
        if not batch:
            break
        if bi:
            # 上一批全否：接着问下一批，并在进度条上说清楚「还在找、不是卡住了」
            _dp_progress_update("draft", message="%s：前 %d 条都不合适，继续评估第 %d/%d 批…"
                                                 % (platform_label, bi * DP_MAX_ASSESS, bi + 1, batches))
        results = {}
        with ThreadPoolExecutor(max_workers=DP_ASSESS_WORKERS) as ex:
            for hid, obj, err in ex.map(_assess, batch):
                results[hid] = (obj, err)
        for hotspot in batch:           # 偏好优先、其余按热度，取第一个可用的
            pref_hit = "_pref_rank" in hotspot
            obj, err = results.get(hotspot["id"], (None, "missing"))
            if err is not None:
                # 评估不通就别硬拦，热点是有时效的；记一笔继续用
                app_log("warn", "daily_pipeline.assess_failed", hotspot_id=hotspot.get("id"), error=err)
                return hotspot, (_pref_label(hotspot) + "（LLM 评估异常，按偏好放行）" if pref_hit
                                 else "LLM 评估异常，按热度放行")
            if not obj.get("suitable"):
                rejected += 1
                why = str(obj.get("reason") or "")
                app_log("info", "daily_pipeline.assess_rejected", hotspot_id=hotspot.get("id"),
                        title=hotspot.get("title"), reason=why)
                if why and not _dp_reject_reason_is_hard(why):
                    soft_rejected.append(hotspot)
                continue
            suggested = obj.get("suggested_platforms") or []
            if suggested and platform not in suggested:
                rejected += 1
                why = "更适合 " + ",".join([str(x) for x in suggested])
                app_log("info", "daily_pipeline.assess_other_platform", hotspot_id=hotspot.get("id"),
                        title=hotspot.get("title"), suggested=",".join([str(x) for x in suggested]))
                soft_rejected.append(hotspot)
                continue
            reason = str(obj.get("reason") or "LLM 判定适合")
            return hotspot, (_pref_label(hotspot) + "：" + reason if pref_hit else reason)
        # 这一批又全否了。已经评估够多、兜底候选也攒够了，就别把剩下几十条问完：
        # 微信这种「LLM 全否」的场景，后面批次基本问不出「适合」的，纯烧调用和等待时间
        if len(soft_rejected) >= DP_FALLBACK_MIN_SOFT and (bi + 1) * DP_MAX_ASSESS >= DP_FALLBACK_MIN_ASSESSED:
            app_log("info", "daily_pipeline.assess_stop_early", platform=platform,
                    assessed=(bi + 1) * DP_MAX_ASSESS, soft=len(soft_rejected))
            break
    # 评估完的候选一条都不合适：按配置降级放行，别让当天篇数因为筛热点落空
    if bool(cfg.get("fallback_rejected", True)) and pool:
        # 优先拿「只是不适合这个平台」的那批（soft_rejected）；一条都没有才退到热度最高那条
        top = soft_rejected[0] if soft_rejected else pool[0]
        by_pref = "_pref_rank" in top
        app_log("warn", "daily_pipeline.assess_all_rejected_fallback", platform=platform,
                candidates=len(pool), soft=len(soft_rejected),
                hotspot_id=top.get("id"), title=top.get("title"))
        return top, ("LLM 判定 %d 条候选都不适合该平台，降级按%s取「%s」成稿"
                     "（已剔除涉政/低俗等有硬伤的题材，发布前自检还会再拦一道）"
                     % (len(pool), "偏好话题" if by_pref else "热度", (top.get("title") or "")[:40]))
    return None, "%d 条候选被规则排除、%d 条被 LLM 判定不适合该平台（另有 %d 条涉政等硬拦题材已提前筛掉）%s" \
                 % (ruled_out, rejected, risk_out, scope_tip)



# ── 成稿 ─────────────────────────────────────────────────────────────────────
def dp_draft_one(platform, cfg=None):
    """给指定平台产出一组稿并存起来（不发布）。返回 dict 结果。

    每个阶段都往 DP_RUN 里写一笔进度：选题那步要并发问 LLM，写正文更慢，
    用户点了「立刻成稿」之后总得知道现在卡在哪。
    """
    platform_label = hotspot_publish_platform_name(platform)
    task = dp_task_config(platform, cfg)
    task_sources = [s for s in (task.get("sources") or []) if s]
    # 今日选题方向（选题中心提前定）：有则跳过热点挑选，直接按方向成稿；
    # 带预生成内容时连模型都不过，直接入库。取一次即消耗，当天剩余篇数回落热点流程。
    direction = dp_pop_daily_direction(platform)
    direction_pregen = direction.get("pregen") if direction else None
    hotspot = None
    reason = ""
    if direction:
        reason = "今日选题方向"
        with get_db() as conn:
            cur = conn.execute(
                "INSERT INTO hotspots (title, platform, heat_score, url) VALUES (?, 'direction', 0, '')",
                (direction["topic"],),
            )
            conn.commit()
            hotspot = {"id": cur.lastrowid, "title": direction["topic"],
                       "platform": "direction", "heat_score": 0}
        _dp_progress_update("draft", "pick", platform=platform, platform_label=platform_label,
                            current_title=hotspot["title"],
                            message="%s：使用今日选题方向《%s》%s" % (
                                platform_label, hotspot["title"],
                                "（预生成内容直用）" if direction_pregen else "，按方向生成…"))
    else:
        _dp_progress_update("draft", "pick", platform=platform, platform_label=platform_label,
                            current_title="", message="%s：正在挑热点（含 LLM 评估）…" % platform_label)
        hotspot, reason = dp_pick_hotspot(platform, task)
        if not hotspot and task_sources:
            # 勾了源、库里却没有这些源的近期热点（刚配好还没抓过，或今天一直没轮到它们）：
            # 现抓一把再挑一次，否则「选了源」会变成「永远挑不到」。
            _dp_progress_update("draft", "refresh", platform=platform, platform_label=platform_label,
                                message="%s：勾选的源还没抓到近期热点，现抓一把（%s）…"
                                        % (platform_label, "、".join(_dp_source_labels(task_sources)[:4])))
            try:
                _dp_refresh_hotspots(sources=task_sources, force=True)
            except Exception as exc:
                app_log("warn", "daily_pipeline.task_source_refresh_failed",
                        platform=platform, error=str(exc))
            hotspot, reason = dp_pick_hotspot(platform, task)
    if not hotspot:
        _dp_progress_update("draft", message="%s：%s" % (platform_label, reason))
        return {"ok": False, "skipped": True, "reason": reason}
    _dp_progress_update("draft", "write", platform=platform, platform_label=platform_label,
                        current_title=hotspot.get("title") or "",
                        message="%s：正在写《%s》" % (platform_label, hotspot.get("title") or ""))
    style_key = normalize_style_key(platform, task.get("style_key") or None)
    risk_level = task.get("risk_level") or DEFAULT_RISK_LEVEL
    hotspot_id = hotspot["id"]
    # 先占位建行（status=drafting），避免同一热点被两轮同时选中；
    # 也避免用 enqueue_hotspot 建成 queued 被手动队列 worker 抢去提前发。
    with get_db() as conn:
        dup = conn.execute(
            "SELECT id FROM hotspot_publish_queue WHERE hotspot_id=? AND target_platform=?"
            " AND status IN ('queued','running','stopped','drafting','drafted')",
            (hotspot_id, platform),
        ).fetchone()
        if dup:
            return {"ok": False, "skipped": True, "reason": "该热点已在队列中", "queue_id": dup["id"]}
        cur = conn.execute(
            "INSERT INTO hotspot_publish_queue (hotspot_id, target_platform, style_key, risk_level, status)"
            " VALUES (?,?,?,?,'drafting')",
            (hotspot_id, platform, style_key, risk_level),
        )
        conn.commit()
        queue_id = cur.lastrowid
    app_log("info", "daily_pipeline.draft_start", queue_id=queue_id, hotspot_id=hotspot_id,
            platform=platform, title=hotspot.get("title"), reason=reason,
            direction=bool(direction), pregen=bool(direction_pregen))
    try:
        if direction and direction_pregen and str(direction_pregen.get("content") or "").strip():
            # 预生成内容直用：风格中心提前生成好的稿子，不再过模型
            article = {
                "title": str(direction_pregen.get("title") or hotspot["title"]).strip()[:60],
                "content": str(direction_pregen["content"]).strip(),
            }
        elif direction:
            article = generate_hotspot_commentary(
                hotspot["title"],
                platform_label="选题方向",
                target_platform=platform,
                style_key=style_key,
            )
        else:
            article = generate_hotspot_commentary(
                hotspot["title"],
                platform_label=hotspot_source_label(hotspot.get("platform")),
                target_platform=platform,
                style_key=style_key,
            )
    except Exception as exc:
        mark_hotspot_queue_status(queue_id, "failed", error_msg="成稿失败: %s" % exc, finished=True)
        app_log("error", "daily_pipeline.draft_failed", queue_id=queue_id, error=str(exc))
        _dp_progress_update("draft", message="%s：成稿失败 %s" % (platform_label, exc))
        return {"ok": False, "queue_id": queue_id, "reason": "成稿失败: %s" % exc}
    _dp_progress_update("draft", "audit", message="%s：发布前自检…" % platform_label)
    # 发布前自检提前到成稿阶段：宁可现在换一篇，也别等到发布时才炸
    audit = audit_article_before_publish(article, "每日流水线成稿自检")
    if not audit.get("passed"):
        detail = "；".join(audit.get("errors") or []) or "未通过发布前自检"
        mark_hotspot_queue_status(queue_id, "failed", error_msg="自检不通过: %s" % detail, finished=True)
        app_log("warn", "daily_pipeline.audit_failed", queue_id=queue_id, detail=detail)
        _dp_progress_update("draft", message="%s：自检不通过（%s），这篇作废" % (platform_label, detail))
        return {"ok": False, "queue_id": queue_id, "reason": "自检不通过: %s" % detail, "audit": audit}
    _dp_progress_update("draft", "save", message="%s：存稿入库…" % platform_label)
    # summary 存正文摘要（去 HTML/空白取前 120 字）。
    # 事故修复：之前这里写的是「每日流水线 - 平台 - 风格 - 热点标题」元信息，
    # 文章列表/今日发布卡的摘要全变成流水线日志。追踪信息在队列 result_json 里有，不丢。
    _plain = re.sub(r"<[^>]+>", " ", article.get("content") or "")
    _plain = re.sub(r"\s+", " ", _plain).strip()
    summary = _plain[:120]
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO articles (title, content, summary) VALUES (?,?,?)",
            (article["title"], article["content"], summary),
        )
        conn.commit()
        article_id = cur.lastrowid
    mark_hotspot_queue_status(queue_id, "drafted", article_id=article_id, finished=True,
                              result={"stage": "drafted", "reason": reason, "audit": audit})
    app_log("info", "daily_pipeline.draft_ok", queue_id=queue_id, article_id=article_id,
            title=article["title"], content_len=len(article["content"]))
    return {"ok": True, "queue_id": queue_id, "article_id": article_id,
            "title": article["title"], "hotspot_title": hotspot["title"], "reason": reason}


def dp_run_draft(cfg=None, platforms=None, report_empty=False, force=0, replace=False):
    """成稿一轮：指定平台（默认所有开着的任务）各自补齐到自己的当天篇数。

    参数:
        report_empty: 手动点「立刻成稿」时为 True。没活干时也写一条进度，
                      让界面给个「已攒够，无需成稿」的回执；调度循环空转不打扰界面。
        force: 手动场景下「忽略当天配额，至少再成 N 篇」。默认 0 = 严格按配额补齐。
               用户看图不满意、想多要一篇时用；定时循环永远传 0，不会超额。
        replace: 手动场景下先把这些平台当前的待发存稿作废（status='discarded'）再成新的。
                 用户说「这篇主题我不满意，换一篇」走的就是这条——不作废的话，
                 待发队列先进先出，下一轮发布的还是旧那篇，等于白换。
    """
    cfg = cfg or get_daily_pipeline_config()
    targets = [p for p in (platforms or cfg["platforms"]) if p in HOTSPOT_PUBLISH_PLATFORMS]
    stats = {"drafted": 0, "skipped": 0, "failed": 0, "discarded": 0, "details": []}
    if replace and targets:
        dropped = _dp_discard_drafted(targets, reason="手动重新成稿，旧存稿作废")
        stats["discarded"] = len(dropped)
        stats["details"].extend(dropped)
    todo = []
    for platform in targets:
        task = dp_task_config(platform, cfg)
        have = int(dp_platform_progress(platform)["drafted_today"])
        want = int(task["daily_count"])
        if force:
            # 忽略配额：在「已攒够的数量」之上再要 force 篇。
            # 注意用 have 而不是 0，否则一次手动点击会把当天配额的差额全补齐（比如
            # daily_count=4、已有 3 篇时点一下会连成 4 篇），那不是用户要的。
            want = max(want, have + int(force))
        gap = want - have
        if gap > 0:
            todo.append((platform, task, gap, want))
    if not todo:
        stats["details"].append({"action": "idle", "reason": "各平台今天的篇数已攒够"})
        if report_empty:
            _dp_progress_begin("draft", 0)
            _dp_progress_finish("draft", "各平台今天的篇数已攒够，不用再成稿")
        return stats
    total = sum(gap for _p, _t, gap, _w in todo)
    _dp_progress_begin("draft", total)
    if stats["discarded"]:
        _dp_progress_update("draft", "queued", total=total,
                            message="已作废 %d 篇旧存稿，本轮重新成稿 %d 篇"
                                    % (stats["discarded"], total))
    else:
        _dp_progress_update("draft", "queued", total=total,
                            message="本轮计划成稿 %d 篇，涉及 %d 个平台" % (total, len(todo)))
    # 刷热榜。勾了源的任务先刷「它们勾的那几个源」（用户选什么就抓什么），
    # 还有没勾源的任务时才额外走一次全局轮转——全都有源就没必要轮转，省掉那几十秒。
    refresh_tasks = [t for _p, t, _g, _w in todo if t.get("refresh_before_draft")]
    if refresh_tasks:
        explicit = []
        for _t in refresh_tasks:
            for _sid in (_t.get("sources") or []):
                if _sid not in explicit:
                    explicit.append(_sid)
        jobs = []
        if explicit:
            jobs.append((explicit[:DP_MAX_SOURCES * 3],
                         "先刷新勾选的 %d 个热榜源…" % min(len(explicit), DP_MAX_SOURCES * 3)))
        if any(not (_t.get("sources") or []) for _t in refresh_tasks):
            jobs.append((None, "再按全局轮转刷新一遍热榜…"))
        for _srcs, _tip in jobs:
            _dp_progress_update("draft", "refresh", message=_tip)
            try:
                # limit_sources 交给函数自己按「显式/轮转」取默认值
                _dp_refresh_hotspots(sources=_srcs)
            except Exception as exc:
                app_log("warn", "daily_pipeline.refresh_failed", error=str(exc))
                _dp_progress_update("draft", message="刷热榜失败，继续用库里的热点：%s" % exc)
    for platform, task, _gap, want in todo:
        retry_left = DP_MAX_FAILED_RETRY
        while True:
            progress = dp_platform_progress(platform)
            if progress["drafted_today"] >= want:
                break
            res = dp_draft_one(platform, cfg)
            res["platform"] = platform
            stats["details"].append(res)
            if res.get("ok"):
                stats["drafted"] += 1
            elif res.get("skipped"):
                stats["skipped"] += 1
            else:
                stats["failed"] += 1
            _dp_progress_update("draft", **_dp_progress_counts(stats, total))
            if res.get("ok"):
                continue
            if not res.get("skipped") and retry_left > 0:
                # 成稿失败/自检没过：换一条再试。选题是确定性的（同样的候选给同样的结果），
                # 但失败那条已经进了队列会被排除掉，换一条就是新候选，值得再给一次机会。
                retry_left -= 1
                _dp_progress_update("draft", "pick",
                                    message="%s：这一条没过（%s），换一条再试…"
                                            % (hotspot_publish_platform_name(platform),
                                               str(res.get("reason") or "")[:60]))
                continue
            break      # 这一轮这个平台没法再往下走，等下一轮
    if stats["drafted"]:
        msg = _dp_progress_summary("draft", stats)
        if stats["discarded"]:
            msg = "已作废 %d 篇旧存稿，" % stats["discarded"] + msg
    else:
        # 一篇都没成：必须带上原因，不然界面只显示「完成 0 篇」，用户根本不知道卡在哪
        msg = "本轮没有成稿 —— " + (_dp_progress_blocker(stats) or "没有可用热点")
    _dp_progress_finish("draft", msg)
    app_log("info", "daily_pipeline.draft_round_done",
            drafted=stats["drafted"], skipped=stats["skipped"], failed=stats["failed"],
            discarded=stats["discarded"])
    return stats



# ── 统一发布 ─────────────────────────────────────────────────────────────────
# 发布失败后允许重试的队列行计数（进程内；服务重启后清零，重来一遍也不亏）。
#
# 事故背景：微信公众号 2026-09-17 那篇（q=394）唯一一次发布尝试撞上「编辑器超时、
# 页面 needsLogin」，一次失败就被永久标成 failed，同时当天也被记成「已发」，
# 结果是那天一篇没出去、稿子也彻底废了。但这类错误（超时 / 未登录 / 封面来源失败）
# 全是临时的，值得原样留着下一轮再试；只有风控硬拦（blocked）才是一次性死刑。
DP_PUBLISH_ROW_RETRY = {}
DP_PUBLISH_ROW_MAX_RETRY = 2

# 发布整轮失败后的当日重试节奏（进程内；重启清零）。
# 一个平台一轮里一篇都没发出去（且不是没稿可发），说明是临时故障，隔 DP_PUBLISH_RETRY_GAP 秒
# 再整轮重试；试满 DP_PUBLISH_MAX_DAY_TRIES 次才认下这一天。
# 为什么要限制次数：每轮发布都要开 Chrome、等编辑器，真出故障（profile 坏了、代理不通）
# 时不限制就是每分钟白开一次浏览器，一整天下来比不重试还糟。
DP_PUBLISH_DAY_TRIES = {}
DP_PUBLISH_MAX_DAY_TRIES = 3

# 发布时发现登录失效：把登录页拉起来等用户扫码，扫完接着发（默认 180 秒，配置可改）。
# 为什么不是「跳过 + 提示」：定时任务多数在没人看着的时候跑，一句提示等于当天白跑，
# 用户往往第二天才发现「好几天没发出去」。等扫码期间进度里带 login_wait 字段，
# 前端据此弹出二维码；扫码一成功（_lc_state 走 CDP 读实时 cookie，3 秒内就能看到）
# 立刻返回 True，发布流程继续。
DP_LOGIN_POLL_GAP = 3.0
DP_PUBLISH_RETRY_GAP = 620.0      # 秒；>10 分钟，给平台侧临时故障留恢复时间


def _dp_publish_error_is_hard(exc):
    """发布异常是不是「重试也没用」的硬拦（风控/内容违法），而不是临时故障。"""
    payload = getattr(exc, "payload", None) or {}
    if isinstance(payload, dict) and payload.get("blocked"):
        return True
    return getattr(exc, "status", 500) == 400


def _dp_defer_publish_row(queue_id, detail, stats, platform, title=None):
    """临时发布失败时把稿子退回「待发布」，返回 True 表示已退（调用方别再标 failed）。

    只退 DP_PUBLISH_ROW_MAX_RETRY 次：一个平台真出故障（比如 profile 坏了）时，
    无限退回会让每一轮发布都去开 Chrome 白跑一遍，反而拖垮整条流水线。
    退回的稿子 error_msg 留着失败原因，界面的待发布清单里能看见为什么。
    """
    tries = DP_PUBLISH_ROW_RETRY.get(queue_id, 0) + 1
    DP_PUBLISH_ROW_RETRY[queue_id] = tries
    if tries > DP_PUBLISH_ROW_MAX_RETRY:
        return False
    mark_hotspot_queue_status(queue_id, "drafted",
                              error_msg="第 %d 次发布失败（临时故障），已退回待发布、稍后重试：%s"
                                        % (tries, detail))
    stats["deferred"] += 1
    stats["details"].append({"platform": platform, "queue_id": queue_id, "action": "deferred",
                             "reason": detail, "tries": tries, "title": title})
    app_log("warn", "daily_pipeline.publish_deferred", queue_id=queue_id,
            platform=platform, tries=tries, error=str(detail)[:200])
    return True


def _dp_login_ok(platform):
    """发布前确认专用 Chrome 里该平台是登录态。拿不到判定就放行（别把发布卡死）。"""
    try:
        state = _lc_state(platform)
    except Exception as exc:
        app_log("warn", "daily_pipeline.login_check_failed", platform=platform, error=str(exc))
        return True, "登录态未知，按放行处理"
    return bool(state.get("logged_in")), state.get("txt") or ""


def _dp_login_wait_clear():
    """把「正在等扫码」这个标记从进度里摘掉（不摘的话前端的二维码弹窗关不掉）。"""
    p = _dp_progress_state("publish")
    if isinstance(p, dict):
        p.pop("login_wait", None)


def _dp_wait_platform_login(platform, timeout=None, gap=DP_LOGIN_POLL_GAP,
                            opener=None, state_reader=None, sleeper=None):
    """登录失效时把该平台登录页拉起来、等用户扫码，扫完返回 True（发布接着走）。

    参数:
        platform: 平台 id。
        timeout: 等多久放弃（秒）；默认读配置 login_wait_seconds（180）。
        gap: 轮询间隔秒数。
        opener / state_reader / sleeper: 只给测试打桩用，正常运行不要传。

    返回值:
        (ok, txt)：ok=True 表示已经是登录态，调用方可以继续发布。

    说明:
        - 拉登录页用 login_center.lc_open_login_qrcode()：它会在**发帖专用的那个
          Chrome profile** 里打开登录页，所以扫码结果直接落在发布要用的 profile 上，
          不需要用户再去别处登录。
        - 轮询直接读 _lc_state()（3 秒缓存），不经过 dp_platform_login 的 60 秒缓存：
          否则用户扫完码还要等一分钟才生效，看着像「扫了没用」。
        - 进程内会持续往进度里写 login_wait，前端据此弹二维码；结束时必须摘掉。
    """
    label = hotspot_publish_platform_name(platform)
    try:
        timeout = float(timeout if timeout is not None else (
            get_daily_pipeline_config().get("login_wait_seconds") or 180))
    except Exception:
        timeout = 180.0
    timeout = max(5.0, timeout)
    opener = opener or (lambda p: lc_open_login_qrcode(p))
    state_reader = state_reader or _lc_state
    sleeper = sleeper or time.sleep

    # 先把登录页拉起来：Chrome 窗口里会直接出现二维码，用户即使没开这个页面也能扫
    opened, hint = False, ""
    try:
        payload, _status = opener(platform)
        payload = payload or {}
        opened = bool(payload.get("ok"))
        if payload.get("logged_in"):
            _dp_login_wait_clear()
            return True, payload.get("txt") or "已是登录态"
        hint = payload.get("msg") or payload.get("txt") or ("已拉起 %s 登录页" % label)
    except Exception as exc:
        hint = "拉起登录页失败：%s" % exc
        app_log("warn", "daily_pipeline.login_popup_failed", platform=platform, error=str(exc))

    started = time.time()
    if opened:
        app_log("info", "daily_pipeline.login_wait_start", platform=platform,
                timeout=int(timeout))
    else:
        # 二维码没出来（Chrome 起不来 / 平台没配登录页）也照样等一会儿：
        # 用户可能自己从「账号管理」扫上。但这条要记 warn —— 否则事后只看到
        # 「等扫码超时」，根本不知道是没人扫还是压根没弹出码。
        app_log("warn", "daily_pipeline.login_wait_no_qr", platform=platform,
                timeout=int(timeout), hint=hint)
    while True:
        remain = timeout - (time.time() - started)
        if remain <= 0:
            break
        _dp_progress_update(
            "publish", "login_wait",
            login_wait={"platform": platform, "label": label, "started": started,
                        "timeout": int(timeout), "remain": int(max(0, remain)),
                        "opened": opened, "hint": hint},
            message="%s：登录已失效，请在弹出的二维码上扫码（最多等 %d 秒，扫完自动继续发布）"
                    % (label, int(timeout)))
        try:
            st = state_reader(platform) or {}
        except Exception as exc:
            app_log("warn", "daily_pipeline.login_wait_probe_failed",
                    platform=platform, error=str(exc))
            st = {}
        if st.get("logged_in"):
            _dp_login_wait_clear()
            app_log("info", "daily_pipeline.login_wait_ok", platform=platform,
                    waited=round(time.time() - started, 1))
            _dp_progress_update("publish", "publish",
                                message="%s：扫码成功，继续发布" % label)
            return True, st.get("txt") or "扫码登录成功"
        sleeper(gap)

    _dp_login_wait_clear()
    app_log("warn", "daily_pipeline.login_wait_timeout", platform=platform,
            waited=round(time.time() - started, 1))
    return False, "等扫码 %d 秒超时（%s）" % (int(timeout), hint)


# 登录态也要给界面标出来——不然「立刻发布」被跳过时，用户只能从一句
# 含糊的进度文案里猜原因（曾经猜到「是不是没有存稿」）。但 Chrome 没运行时
# _lc_state 要读 cookie 库，不能跟着 10 秒一次的状态轮询走，所以加层缓存。
_DP_LOGIN_CACHE = {}
DP_LOGIN_CACHE_TTL = 60.0


def dp_platform_login(platform, force=False):
    """带缓存的登录态，给界面展示用。返回 {"ok": bool, "txt": str}。"""
    now = time.time()
    hit = _DP_LOGIN_CACHE.get(platform)
    if hit and not force and now - hit["at"] < DP_LOGIN_CACHE_TTL:
        return {"ok": hit["ok"], "txt": hit["txt"]}
    try:
        state = _lc_state(platform)
        item = {"ok": bool(state.get("logged_in")), "txt": state.get("txt") or ""}
    except Exception as exc:
        # 探测失败不当成「未登录」——虚报一个红标会把人无谓地赶去重扫码
        app_log("warn", "daily_pipeline.login_probe_failed", platform=platform, error=str(exc))
        item = {"ok": True, "txt": "登录态未知，按正常处理"}
    _DP_LOGIN_CACHE[platform] = {"at": now, "ok": item["ok"], "txt": item["txt"]}
    return item


def dp_platform_login_cached_clear():
    """发布动作跑完后清一次，让界面上的登录标尽快反映真实结果。"""
    _DP_LOGIN_CACHE.clear()


def dp_publish_drafted(cfg=None, limit_per_platform=None, platforms=None, report_empty=False,
                       only_queue_ids=None):
    """把存着的稿子按平台串行发出去。返回统计。

    参数:
        platforms: 只发这些平台；为空则发配置里的全部平台。
                   调度循环用它跳过「今天已经发过」的平台。
        report_empty: 手动点「立刻发布」时为 True，没稿可发也写一条进度给界面回执。
        only_queue_ids: 只发这几条队列行（风格中心「立即发布」用）。给了它就不按
                   daily_count 截断——那是「今天该发几篇」的配额，跟「用户点名发这一篇」无关。
                   不传则维持原行为（该平台所有待发存稿）。

    返回值:
        dict，除了计数还带 attempted（真跑过的平台，可以记为当天已发）、
        login_skipped（因为没登录跳过的平台，当天要留着重试）和
        deferred（临时失败、稿子已退回待发布的条数）。
    """
    cfg = cfg or get_daily_pipeline_config()
    targets = [p for p in (platforms or cfg["platforms"]) if p in HOTSPOT_PUBLISH_PLATFORMS]
    # 登录失效时自动拉起扫码（全局开关，默认开）——见 _dp_wait_platform_login
    login_popup = bool(cfg.get("login_popup", True))
    stats = {"published": 0, "failed": 0, "skipped": 0, "deferred": 0, "details": [],
             "attempted": [], "login_skipped": []}
    # 先把「每个平台要发哪几篇」算清楚，进度条才知道一共几篇（登录检查照旧放在后面）
    only_ids = None
    if only_queue_ids:
        only_ids = set()
        for raw in only_queue_ids:
            try:
                only_ids.add(int(raw))
            except (TypeError, ValueError):
                continue
    plan = []
    for platform in targets:
        task = dp_task_config(platform, cfg)
        rows = dp_drafted_rows(platform)
        if only_ids is not None:
            # 点名发某几条：不受 daily_count 配额截断（那是「今天该发几篇」，不是用户指令）
            rows = [r for r in rows if int(r["id"]) in only_ids]
        else:
            cap = limit_per_platform if limit_per_platform is not None else task["daily_count"]
            rows = rows[:max(0, int(cap))]
        plan.append((platform, task, rows))
    total = sum(len(rows) for _p, _t, rows in plan)
    _dp_progress_begin("publish", total)
    _dp_progress_update("publish", "publish", total=total,
                        message="本轮计划发布 %d 篇，涉及 %d 个平台" % (total, len(plan)))
    for platform, task, rows in plan:
        platform_label = hotspot_publish_platform_name(platform)
        ok, login_txt = _dp_login_ok(platform)
        if not ok and login_popup and rows:
            # 只有「有稿要发」才值得把登录页拉起来等扫码：没稿的时候弹个码纯打扰。
            # 等到了就接着往下走（用户不用手动再点一次「立刻发布」）；
            # 等不到（超时/拉不起来）就照旧跳过，稿子留着，下一轮还能再来。
            ok, wait_txt = _dp_wait_platform_login(platform)
            login_txt = wait_txt if ok else "%s；%s" % (login_txt, wait_txt)
        if not ok:
            stats["skipped"] += 1
            stats["login_skipped"].append(platform)
            stats["details"].append({"platform": platform, "action": "skipped",
                                     "reason": "未登录，稿子留着下次发：%s" % login_txt})
            app_log("warn", "daily_pipeline.publish_skip_login", platform=platform, detail=login_txt)
            _dp_progress_update("publish", **_dp_progress_counts(stats, total),
                                message="%s：未登录，稿子留着下次发" % platform_label)
            continue
        stats["attempted"].append(platform)
        for row in rows:
            queue_id = row["id"]
            mark_hotspot_queue_status(queue_id, "running", started=True)
            _dp_progress_update("publish", "publish", platform=platform, platform_label=platform_label,
                                current_title=row.get("article_title") or "",
                                message="%s：正在发布《%s》" % (platform_label, row.get("article_title") or ""))
            try:
                result = run_hotspot_comment_publish(
                    row["hotspot_id"],
                    target_platform=platform,
                    risk_level=row.get("risk_level") or task.get("risk_level"),
                    article_id=row.get("article_id"),
                    queue_id=queue_id,
                    style_key=row.get("style_key") or None,
                )
                article_id = (result.get("article") or {}).get("id") or row.get("article_id")
                mark_hotspot_queue_status(queue_id, "success", article_id=article_id,
                                          result=result, finished=True)
                stats["published"] += 1
                stats["details"].append({"platform": platform, "queue_id": queue_id,
                                         "action": "published", "title": row.get("article_title"),
                                         "article_id": article_id})
                app_log("info", "daily_pipeline.publish_ok", queue_id=queue_id, article_id=article_id)
            except HotspotPublishError as exc:
                payload = exc.payload or {"detail": str(exc)}
                detail = payload.get("detail") if isinstance(payload, dict) else str(exc)
                if not _dp_publish_error_is_hard(exc) and _dp_defer_publish_row(
                        queue_id, detail, stats, platform, row.get("article_title")):
                    pass
                else:
                    mark_hotspot_queue_status(queue_id, "failed", result=payload,
                                              error_msg=detail, finished=True)
                    stats["failed"] += 1
                    stats["details"].append({"platform": platform, "queue_id": queue_id,
                                             "action": "failed", "reason": detail,
                                             "title": row.get("article_title"),
                                             "article_id": row.get("article_id")})
                    app_log("error", "daily_pipeline.publish_failed", queue_id=queue_id, error=detail)
            except Exception as exc:
                if not _dp_defer_publish_row(queue_id, str(exc), stats, platform,
                                             row.get("article_title")):
                    mark_hotspot_queue_status(queue_id, "failed", error_msg=str(exc), finished=True)
                    stats["failed"] += 1
                    stats["details"].append({"platform": platform, "queue_id": queue_id,
                                             "action": "failed", "reason": str(exc),
                                             "title": row.get("article_title"),
                                             "article_id": row.get("article_id")})
                    app_log("error", "daily_pipeline.publish_exception", queue_id=queue_id, error=str(exc))
            _dp_progress_update("publish", **_dp_progress_counts(stats, total))
    # 「有稿、但登录态掉了」必须单独说清楚。原来它掉进了下面的
    # 「没有待发布的存稿」那条分支（因为 attempted 为空、total 又不为 0），
    # 结果明明队列里躺着 2 篇存稿，界面却提示「没有存稿，先点立刻成稿」——
    # 用户会以为发布功能坏了，实际只是要去重新扫码。
    # 数字用该平台**全部**待发存稿数，不用 plan 里截断后的篇数（plan 按每天
    # daily_count 截过），否则界面写着「待发 2」而提示说「1 篇」，又是一个对不上。
    login_pending = 0
    for _p in stats["login_skipped"]:
        try:
            login_pending += len(dp_drafted_rows(_p))
        except Exception as exc:  # noqa: BLE001
            app_log("warn", "daily_pipeline.login_pending_count_failed",
                    platform=_p, error=str(exc))
    if stats["published"]:
        msg = _dp_progress_summary("publish", stats)
    elif stats["deferred"] and not stats["failed"]:
        msg = "本轮没有发出去（临时故障），%d 篇稿子已退回待发布，稍后自动重试" % stats["deferred"]
    elif stats["attempted"]:
        msg = "本轮没有发布成功 —— " + (_dp_progress_blocker(stats) or "逐条发布都失败了")
    elif login_pending:
        names = "、".join(hotspot_publish_platform_name(p) for p in stats["login_skipped"])
        msg = ("%s 登录已失效，%d 篇稿子留着没发 —— 去「账号管理」重新扫码登录，再点「立刻发布」"
               % (names, login_pending))
    elif report_empty or total == 0:
        msg = "没有待发布的存稿，先点「立刻成稿」攒一篇"
    else:
        msg = "本轮没有可发布的平台（未登录的都跳过了）"
    _dp_progress_finish("publish", msg)
    app_log("info", "daily_pipeline.publish_round_done",
            published=stats["published"], failed=stats["failed"], skipped=stats["skipped"],
            deferred=stats["deferred"])
    return stats


# ── 调度 ─────────────────────────────────────────────────────────────────────
DP_RUN = {"drafting": False, "publishing": False, "last_draft": None, "last_publish": None,
          "draft_progress": None, "publish_progress": None}
_dp_lock = threading.Lock()


# ── 运行进度 ─────────────────────────────────────────────────────────────────
# 「立刻成稿」一篇要调一次 LLM（实测单篇几十秒到两三分钟），一轮可能跑好几分钟。
# 只给一个「成稿中」角标，用户完全不知道跑到哪一步了，所以这里把阶段、第几篇/共几篇、
# 当前热点标题、各阶段耗时都记在内存里，前端按秒轮询问着画进度条。
# 权重的用途：一篇稿内部的阶段也占进度条的一段（选题 20%、写正文 72%…），
# 否则写正文那两分钟进度条会纹丝不动，看着像卡死。
DP_STAGE_WEIGHTS = {
    "queued": 0.02, "refresh": 0.05, "pick": 0.20, "write": 0.72,
    "audit": 0.90, "save": 0.97, "publish": 0.85, "done": 1.0,
    # 等扫码是发布阶段里的一个岔路，不是独立阶段（不进 DP_STAGE_ORDER）：
    # 给它个固定权重，进度条停在半路而不是掉回 0.3 那种「刚要开始」的观感
    "login_wait": 0.5,
}
DP_STAGE_LABELS = {
    "queued": "准备中", "refresh": "刷新热榜", "pick": "选题评估", "write": "撰写正文",
    "audit": "发布前自检", "save": "存稿入库", "publish": "发布到平台", "done": "已完成",
    "login_wait": "等待扫码登录",
}
# 阶段顺序（用于「阶段内按时间把进度往下一档推」）
DP_STAGE_ORDER = ["queued", "refresh", "pick", "write", "audit", "save", "publish", "done"]
# 各阶段「大概要多久」的粗略预期（秒），只用来让进度条在阶段内匀速往前爬，不做它用。
# 实测：刷热榜 25-40s、选题评估要并发问 LLM（12 条候选约 2 分钟）、写正文 60-150s、发布 1-2 分钟。
DP_STAGE_EXPECT_SECONDS = {"refresh": 40, "pick": 90, "write": 150, "audit": 10, "save": 4, "publish": 70}


def _dp_progress_state(kind):
    """取某一类（draft / publish）的进度对象；没有就返回 None。"""
    p = DP_RUN.get("%s_progress" % kind)
    return p if isinstance(p, dict) else None


def _dp_progress_percent(p):
    """进度百分比。总数不明时（极少见）按时长给个缓爬的估计，别一直停在 0%。"""
    if p.get("phase") == "done":
        return 100
    total = int(p.get("total") or 0)
    if total <= 0:
        return min(90, 3 + int((p.get("elapsed") or 0) * 4))
    phase = p.get("phase") or "queued"
    weight = DP_STAGE_WEIGHTS.get(phase, 0.3)
    next_weight = _dp_next_stage_weight(phase)
    expect = DP_STAGE_EXPECT_SECONDS.get(phase) or 0
    if next_weight and expect > 0:
        # 阶段内按时间往下一档缓爬：选题评估/写正文动辄一两分钟，权重固定的话
        # 进度条会长时间钉死在一个位置，用户会以为卡住了。最多推到下一档的 80%。
        stage_started = 0.0
        for s in (p.get("steps") or []):
            if s.get("phase") == phase:
                stage_started = s.get("at") or 0.0
        ratio = min(1.0, max(0.0, ((p.get("elapsed") or 0.0) - stage_started) / expect))
        weight += (next_weight - weight) * 0.8 * ratio
    pct = int((int(p.get("done") or 0) + weight) * 100 / total)
    return max(1, min(99, pct))


def _dp_next_stage_weight(phase):
    """当前阶段做完后进度会跳到哪个档（用来做阶段内缓爬的目标）。"""
    try:
        idx = DP_STAGE_ORDER.index(phase)
    except ValueError:
        return None
    if idx + 1 >= len(DP_STAGE_ORDER):
        return None
    return DP_STAGE_WEIGHTS.get(DP_STAGE_ORDER[idx + 1])


def _dp_save_last_run(kind, at_text, stats):
    """把最近一次真正跑过的结果落到 settings 里。

    DP_RUN 是内存态，媒体服务一重启「上次成稿」就空了（工作台每天都会重启），
    所以留一份精简快照：计数 + 最多 10 条非成功明细（界面靠 reason 说清为什么没成）。
    """
    details = []
    for d in (stats.get("details") or []):
        if d.get("ok") or d.get("action") == "published":
            continue
        item = {"platform": d.get("platform"), "action": d.get("action"),
                "reason": str(d.get("reason") or "")[:300]}
        # 带上 queue_id / 标题 / 文章 id，界面那行才能显示成「哪一篇」并能点进文章管理；
        # 只存 platform+action+reason 的话，界面上会退化成一排「任务 #-」
        if d.get("queue_id"):
            item["queue_id"] = d["queue_id"]
        if d.get("article_id"):
            item["article_id"] = d["article_id"]
        title = d.get("title") or d.get("hotspot_title") or d.get("article_title")
        if title:
            item["title"] = str(title)[:80]
        details.append(item)
        if len(details) >= 10:
            break
    payload = {"at": at_text, "stats": {
        "drafted": stats.get("drafted", 0),
        "published": stats.get("published", 0),
        "skipped": stats.get("skipped", 0),
        "failed": stats.get("failed", 0),
        "deferred": stats.get("deferred", 0),
        "details": details,
    }}
    try:
        _dp_write_setting("daily_pipeline_last_%s" % kind, payload)
    except Exception as exc:
        app_log("warn", "daily_pipeline.save_last_run_failed", kind=kind, error=str(exc))


def _dp_load_last_run(kind):
    # 注意 _dp_read_setting 内部会 dict(default)，default 不能给 None
    data = _dp_read_setting("daily_pipeline_last_%s" % kind, {})
    return data if isinstance(data, dict) and data.get("at") else None


def _dp_reject_reason_is_hard(reason):
    """LLM 的否决理由里有没有「题材本身有问题」的信号（涉政/低俗/不实…）。

    有 → 这条不能作为兜底稿源；没有 → 只是「不适合这个平台」，兜底时可以用。
    """
    txt = str(reason or "")
    return any(word in txt for word in DP_REJECT_HARD_WORDS)


def _dp_progress_blocker(stats, limit=2):
    """本轮没产出时把原因捞出来。

    「成稿完成 0 篇」这种结论用户看不懂——得说清是卡在哪：热点全被 rule/LLM 判不适合该平台、
    今天篇数已攒够、还是未登录被跳过。取前几条拼成一句话给进度条收尾用。
    """
    out = []
    for d in stats.get("details") or []:
        if d.get("ok") or d.get("action") in ("published",):
            continue
        reason = str(d.get("reason") or "").strip()
        if not reason:
            continue
        platform = d.get("platform")
        item = ("%s：%s" % (hotspot_publish_platform_name(platform), reason)) if platform else reason
        if item not in out:
            out.append(item)
        if len(out) >= limit:
            break
    return "；".join(out)


def _dp_progress_begin(kind, total=0, label=""):
    p = {
        "running": True, "kind": kind,
        "label": label or ("成稿" if kind == "draft" else "发布"),
        "phase": "queued", "phase_label": DP_STAGE_LABELS["queued"],
        "total": max(0, int(total or 0)), "done": 0, "ok": 0, "failed": 0, "skipped": 0,
        "platform": "", "platform_label": "", "current_title": "",
        "message": "已提交，后台开始跑", "percent": 0, "elapsed": 0,
        "started_at": time.time(), "finished_at": 0.0,
        "started_text": datetime.datetime.now().strftime("%H:%M:%S"), "finished_text": "",
        "steps": [],
    }
    DP_RUN["%s_progress" % kind] = p
    return p


def _dp_progress_update(kind, phase=None, message=None, **fields):
    """更新进度。phase 变化时顺带记一条阶段流水（前端显示各阶段耗时）。"""
    p = _dp_progress_state(kind)
    if not p:
        return None
    p["running"] = True
    if phase:
        if phase != p.get("phase"):
            p["steps"].append({"phase": phase, "label": DP_STAGE_LABELS.get(phase, phase),
                               "at": round(time.time() - (p.get("started_at") or time.time()), 1)})
            p["steps"] = p["steps"][-12:]
        p["phase"] = phase
        p["phase_label"] = DP_STAGE_LABELS.get(phase, phase)
    if message is not None:
        p["message"] = message
    for key, value in fields.items():
        if value is not None:
            p[key] = value
    p["elapsed"] = round(time.time() - (p.get("started_at") or time.time()), 1)
    p["percent"] = _dp_progress_percent(p)
    return p


def _dp_progress_finish(kind, message=""):
    p = _dp_progress_state(kind)
    if not p:
        return None
    if message:
        p["message"] = message
    p["running"] = False
    p["phase"] = "done"
    p["phase_label"] = DP_STAGE_LABELS["done"]
    p["percent"] = 100
    p["elapsed"] = round(time.time() - (p.get("started_at") or time.time()), 1)
    p["finished_at"] = time.time()
    p["finished_text"] = datetime.datetime.now().strftime("%H:%M:%S")
    p["current_title"] = ""
    DP_RUN["last_progress_at"] = p["finished_at"]
    return p


def _dp_progress_snapshot(kind):
    """给前端的一份快照（含实时耗时）。没跑过这个阶段就返回 None。"""
    p = _dp_progress_state(kind)
    if not p:
        return None
    snap = dict(p)
    snap["steps"] = [dict(s) for s in (p.get("steps") or [])]
    if p.get("running"):
        snap["elapsed"] = round(time.time() - (p.get("started_at") or time.time()), 1)
        snap["percent"] = _dp_progress_percent(snap)
    return snap


def _dp_progress_counts(stats, total):
    """把一轮的统计摊成 done/ok/failed/skipped，进度条按「已处理篇数」推进。"""
    ok = int(stats.get("drafted", stats.get("published", 0)) or 0)
    failed = int(stats.get("failed", 0) or 0)
    skipped = int(stats.get("skipped", 0) or 0)
    # 退回待发布的也算「处理过了」：它这一轮确实跑完了，只是结果留到下一轮，
    # 不计进来的话进度条会停在半路（发布 1 篇临时失败 → done 1/1 但显示 0/1）
    deferred = int(stats.get("deferred", 0) or 0)
    return {"done": ok + failed + skipped + deferred, "ok": ok, "failed": failed,
            "skipped": skipped, "deferred": deferred,
            "total": max(int(total or 0), ok + failed + skipped + deferred)}


def _dp_progress_summary(kind, stats):
    """跑完的收尾文案：让用户一眼看到这一轮到底产出了什么。"""
    ok = int(stats.get("drafted", stats.get("published", 0)) or 0)
    failed = int(stats.get("failed", 0) or 0)
    skipped = int(stats.get("skipped", 0) or 0)
    word = "成稿" if kind == "draft" else "发布"
    parts = ["%s完成 %d 篇" % (word, ok)]
    if failed:
        parts.append("失败 %d 篇" % failed)
    if skipped:
        parts.append("跳过 %d 个" % skipped)
    return "，".join(parts)


def _dp_try_draft(platforms=None, manual=False, force=0, replace=False):
    with _dp_lock:
        if DP_RUN["drafting"]:
            return None
        DP_RUN["drafting"] = True
    try:
        stats = dp_run_draft(platforms=platforms, report_empty=manual,
                             force=force, replace=replace)
        # 空转（各平台当天篇数已够）不覆盖 last_draft：界面上那行「上次成稿」要留
        # 最近一次真正跑过的结果，别因为点了一下「立刻成稿」就变成一排 0
        if stats.get("drafted") or stats.get("skipped") or stats.get("failed"):
            at_text = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            DP_RUN["last_draft"] = {"at": at_text, "stats": stats}
            _dp_save_last_run("draft", at_text, stats)
        # 真成出稿子才推审批卡片。空转（各平台当天篇数已够）不推 ——
        # 定时循环每几分钟就空转一次，推了就是刷屏。
        if stats.get("drafted"):
            _dp_notify_drafted(stats)
        return stats
    finally:
        DP_RUN["drafting"] = False


def _dp_try_publish(limit_per_platform=None, platforms=None, manual=False, only_queue_ids=None):
    with _dp_lock:
        if DP_RUN["publishing"]:
            return None
        DP_RUN["publishing"] = True
    try:
        stats = dp_publish_drafted(limit_per_platform=limit_per_platform, platforms=platforms,
                                   report_empty=manual, only_queue_ids=only_queue_ids)
        if stats.get("published") or stats.get("failed") or stats.get("attempted"):
            at_text = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            DP_RUN["last_publish"] = {"at": at_text, "stats": stats}
            _dp_save_last_run("publish", at_text, stats)
        # 手动点「立刻发布」时 report_empty 的情况不推：什么都没发生，推了是噪音。
        # 该不该推由通知中枢判断，这里只投递「确实跑过一轮发布」这件事。
        if stats.get("attempted") or stats.get("login_skipped"):
            _dp_notify_published(stats)
        return stats
    finally:
        DP_RUN["publishing"] = False
        # 刚探过登录态了，把界面那份缓存作废，登录标立刻跟上
        dp_platform_login_cached_clear()


def _dp_draft_loop():
    """每分钟看一眼：每个开着的任务按自己的成稿间隔独立触发。

    间隔是按「上次为该平台成稿的时刻」算的，存在内存里；服务重启后视作立即到期，
    这样重启当天不会白等一个间隔。
    """
    last_draft_at = {}
    while True:
        try:
            cfg = get_daily_pipeline_config()
            now = time.time()
            due = []
            for platform in cfg["platforms"]:
                task = dp_task_config(platform, cfg)
                gap = max(5, int(task["draft_interval_minutes"])) * 60
                if now - last_draft_at.get(platform, 0) >= gap:
                    due.append(platform)
            if due:
                if _dp_try_draft(platforms=due) is not None:
                    for platform in due:
                        last_draft_at[platform] = now
        except Exception as exc:
            app_log("error", "daily_pipeline.draft_loop_error", error=str(exc))
        time.sleep(60)


def _dp_publish_outcome_by_platform(stats):
    """把这一轮发布结果按平台汇总成 {platform: {"ok": n, "failed": n, "deferred": n}}。"""
    out = {}
    for d in stats.get("details") or []:
        platform = d.get("platform")
        if not platform:
            continue
        bucket = out.setdefault(platform, {"ok": 0, "failed": 0, "deferred": 0})
        action = d.get("action")
        if action == "published":
            bucket["ok"] += 1
        elif action == "failed":
            bucket["failed"] += 1
        elif action == "deferred":
            bucket["deferred"] += 1
    return out


def _dp_publish_loop():
    """每分钟看一眼：到了各自的发布时刻、且今天还没成功发过的平台，就把存稿发出去。

    说明:
        去重按平台记。三种情况不打「当天已发」的日期、当天还会再试：
          1. 未登录被 skip（login_skipped）——登录恢复后立刻接着发；
          2. 临时故障（编辑器超时 / 封面来源失败…）——稿子退回待发布，隔一会儿再来；
          3. 有稿但一篇都没发出去。
        只有「真发成功」或「压根没稿可发」才算这一天的发布完成，避免同一天反复触发。
        （原来只要 attempted 过就记当天已发，于是 09-17 微信一次超时就把整天作废了。）
    """
    while True:
        try:
            cfg = get_daily_pipeline_config()
            enabled = cfg["platforms"]
            if enabled:
                today = _dp_today()
                state = get_daily_pipeline_state()
                by_platform = dict(state.get("last_publish_date_by_platform") or {})
                # 旧数据迁移：老的全局键如果记的就是今天，视作所有平台今天都发过了
                if not by_platform and state.get("last_publish_date") == today:
                    by_platform = {p: today for p in enabled}
                now_hhmm = datetime.datetime.now().strftime("%H:%M")
                now = time.time()
                pending = []
                for p in enabled:
                    if by_platform.get(p) == today:
                        continue
                    if now_hhmm < dp_task_config(p, cfg)["publish_at"]:
                        continue
                    info = DP_PUBLISH_DAY_TRIES.get(p) or {}
                    # 上一轮试败了：隔 DP_PUBLISH_RETRY_GAP 秒再来，别每分钟都去开 Chrome
                    if (info.get("date") == today and info.get("tries")
                            and now - (info.get("last") or 0) < DP_PUBLISH_RETRY_GAP):
                        continue
                    pending.append(p)
                if pending:
                    stats = _dp_try_publish(platforms=pending)
                    if stats is not None:
                        outcomes = _dp_publish_outcome_by_platform(stats)
                        for platform in stats.get("attempted") or []:
                            got = outcomes.get(platform) or {}
                            if got.get("ok"):
                                by_platform[platform] = today
                                DP_PUBLISH_DAY_TRIES.pop(platform, None)
                                continue
                            # 一篇都没出去：这是临时故障（或稿子有硬伤），别把整天作废
                            info = DP_PUBLISH_DAY_TRIES.setdefault(
                                platform, {"date": today, "tries": 0, "last": 0.0})
                            if info.get("date") != today:
                                info.update({"date": today, "tries": 0})
                            info["tries"] = int(info.get("tries") or 0) + 1
                            info["last"] = now
                            if info["tries"] >= DP_PUBLISH_MAX_DAY_TRIES:
                                # 反复失败就认了这天（否则每分钟开一次 Chrome，白耗一整天）
                                by_platform[platform] = today
                                app_log("error", "daily_pipeline.publish_give_up_today",
                                        platform=platform, tries=info["tries"])
                            else:
                                app_log("warn", "daily_pipeline.publish_retry_later",
                                        platform=platform, tries=info["tries"],
                                        gap=int(DP_PUBLISH_RETRY_GAP))
                        done = len([p for p in enabled if by_platform.get(p) == today])
                        _dp_write_setting(DAILY_PIPELINE_STATE_KEY, {
                            "last_publish_date": today if done >= len(enabled) else "",
                            "last_publish_date_by_platform": by_platform,
                            "last_publish_result": stats,
                        })
                        if stats.get("login_skipped"):
                            app_log("info", "daily_pipeline.publish_retry_pending",
                                    platforms=stats["login_skipped"])
        except Exception as exc:
            app_log("error", "daily_pipeline.publish_loop_error", error=str(exc))
        time.sleep(60)



def start_daily_pipeline_scheduler():
    # 上次进程被杀时可能留下 drafting/running 的半成品行，会永久占住那条热点，启动时清掉
    try:
        with get_db() as conn:
            cur = conn.execute(
                "UPDATE hotspot_publish_queue SET status='failed',"
                " error_msg='服务重启，成稿/发布被中断',"
                " finished_at=datetime('now','localtime')"
                " WHERE status='drafting'")
            if cur.rowcount:
                app_log("warn", "daily_pipeline.stale_drafting_cleared", count=cur.rowcount)
            conn.commit()
    except Exception as exc:
        app_log("warn", "daily_pipeline.stale_clear_failed", error=str(exc))
    threading.Thread(target=_dp_draft_loop, daemon=True).start()
    threading.Thread(target=_dp_publish_loop, daemon=True).start()
    app_log("info", "daily_pipeline.scheduler_started")


# ── 路由 ─────────────────────────────────────────────────────────────────────
@app.route("/api/daily-pipeline/config", methods=["GET"])
def get_daily_pipeline_config_api():
    return jsonify({"config": get_daily_pipeline_config(),
                    "platforms": [{"value": p, "label": hotspot_publish_platform_name(p)}
                                  for p in HOTSPOT_PUBLISH_PLATFORMS]})


@app.route("/api/daily-pipeline/config", methods=["POST", "PUT"])
def save_daily_pipeline_config_api():
    data = request.get_json() or {}
    cfg = data.get("config") if isinstance(data.get("config"), dict) else data
    return jsonify({"ok": True, "config": save_daily_pipeline_config(cfg)})


@app.route("/api/daily-pipeline/task", methods=["POST", "PUT"])
def save_daily_pipeline_task_api():
    """只改一个平台任务，避免前端整份覆盖时把别的任务改动冲掉（开关就走这个）。"""
    data = request.get_json() or {}
    platform = str(data.get("platform") or "").strip()
    if platform not in HOTSPOT_PUBLISH_PLATFORMS:
        return jsonify({"ok": False, "detail": "不支持的平台: %s" % platform}), 400
    patch = data.get("task") if isinstance(data.get("task"), dict) else data
    cfg = get_daily_pipeline_config()
    task = dict(cfg["tasks"][platform])
    for field in DP_TASK_FIELDS:
        if field in patch:
            task[field] = patch[field]
    cfg["tasks"][platform] = task
    saved = save_daily_pipeline_config(cfg)
    return jsonify({"ok": True, "config": saved, "task": saved["tasks"][platform]})


@app.route("/api/daily-pipeline/preferred-topics", methods=["GET", "POST"])
def daily_pipeline_preferred_topics_api():
    """读写某平台的偏好话题（选题中心「手动选题」保存走这条）。

    只动 preferred_topics 一个字段：前端「加几条 / 删几条」时不必整份 config 覆盖，
    否则同时编辑两个平台会互相冲掉（整份 save 是后写的赢）。
    """
    if request.method == "GET":
        platform = str(request.args.get("platform") or "").strip()
    else:
        platform = str((request.get_json(silent=True) or {}).get("platform") or "").strip()
    if platform not in HOTSPOT_PUBLISH_PLATFORMS:
        return jsonify({"ok": False, "detail": "不支持的平台: %s" % platform}), 400

    cfg = get_daily_pipeline_config()
    task = dict(cfg["tasks"][platform])
    if request.method == "GET":
        return jsonify({"ok": True, "platform": platform,
                        "preferred_topics": task.get("preferred_topics") or []})

    data = request.get_json(silent=True) or {}
    current = list(task.get("preferred_topics") or [])

    def _key(item):
        if isinstance(item, dict):
            hid = item.get("id")
            return (str(hid) if hid is not None else "", str(item.get("title") or "").strip())
        return ("", str(item or "").strip())

    if "replace" in data:
        current = _dp_sanitize_topics(data.get("replace") or [])
    else:
        rm = {_key(x) for x in (data.get("remove") or [])}
        if rm:
            current = [t for t in current if _key(t) not in rm]
        # 新加的放最前：dp_pick_hotspot 按列表顺序定优先级，刚选的应该最优先
        added = _dp_sanitize_topics(data.get("add") or [])
        if added:
            keep = {_key(t) for t in added}
            current = added + [t for t in current if _key(t) not in keep]

    task["preferred_topics"] = current[:DP_MAX_PREFERRED]
    cfg["tasks"][platform] = task
    saved = save_daily_pipeline_config(cfg)
    final = saved["tasks"][platform]["preferred_topics"]
    app_log("info", "daily_pipeline.preferred_topics_saved", platform=platform,
            added=len(data.get("add") or []), total=len(final))
    return jsonify({"ok": True, "platform": platform, "preferred_topics": final})


@app.route("/api/daily-pipeline/direction", methods=["GET", "POST", "DELETE"])
def daily_pipeline_direction_api():
    """选题中心「给今天的定时任务提前定方向」。

    GET  → 全部平台的今日方向（含 used 状态）。
    POST {platform, category, sub, pregen:{title,content}}：
        category/sub 来自风格中心选题树（大类/细分）；pregen 可选——直接传风格中心
        历史里那条的 title/content，定时成稿时不再过模型。二者至少给一个。
    DELETE {platform} → 撤销该平台今天的方向。
    """
    if request.method == "GET":
        return jsonify({"ok": True, "directions": dp_get_daily_directions()})
    data = request.get_json(silent=True) or {}
    platform = str(data.get("platform") or "").strip()
    if platform not in HOTSPOT_PUBLISH_PLATFORMS:
        return jsonify({"ok": False, "detail": "不支持的平台: %s" % platform}), 400
    if request.method == "DELETE":
        all_dirs = dp_get_daily_directions()
        all_dirs.pop(platform, None)
        _dp_write_setting(DAILY_DIRECTION_KEY, all_dirs)
        return jsonify({"ok": True, "directions": all_dirs})
    category = str(data.get("category") or "").strip()
    sub = str(data.get("sub") or "").strip()
    pregen = data.get("pregen") if isinstance(data.get("pregen"), dict) else None
    if pregen:
        pregen = {"title": str(pregen.get("title") or "").strip()[:80],
                  "content": str(pregen.get("content") or "").strip()}
        if not pregen["content"]:
            pregen = None
    if not (category or sub or pregen):
        return jsonify({"ok": False, "detail": "请先选大类/细分，或挑一条预生成内容"}), 400
    entry = dp_set_daily_direction(platform, category, sub, pregen)
    return jsonify({"ok": True, "platform": platform, "direction": entry})


@app.route("/api/daily-pipeline/preview-pick", methods=["POST"])
def daily_pipeline_preview_pick_api():
    """干跑一次选题：返回「按当前配置（或传入的偏好话题）会挑中哪条热点」。

    只读、不写库、不成稿。用途：
      - 选题中心「手动选题」保存前预览：勾的主题真跑起来会不会被选中、选中的是哪条；
      - 排查「我配了偏好话题为什么没生效」。
    默认关掉 LLM 评估（预览不该等模型几十秒），需要真实模拟成稿时显式传 use_glm_check=true。
    """
    data = request.get_json(silent=True) or {}
    platform = str(data.get("platform") or "").strip()
    if platform not in HOTSPOT_PUBLISH_PLATFORMS:
        return jsonify({"ok": False, "detail": "不支持的平台: %s" % platform}), 400
    cfg = dp_task_config(platform)
    if isinstance(data.get("preferred_topics"), list):
        cfg["preferred_topics"] = _dp_sanitize_topics(data["preferred_topics"])
    cfg["use_glm_check"] = bool(data.get("use_glm_check", False))
    host, reason = dp_pick_hotspot(platform, cfg)
    return jsonify({
        "ok": True,
        "platform": platform,
        "platform_label": hotspot_publish_platform_name(platform),
        "picked": None if not host else {
            "id": host.get("id"),
            "title": host.get("title"),
            "platform": host.get("platform") or "",
            "platform_label": _hotspot_source_label(host.get("platform")),
            "heat_score": int(host.get("heat_score") or 0),
            "fetched_at": host.get("fetched_at") or "",
            "pref_exact": bool(host.get("_pref_exact")),
            "pref_score": round(float(host.get("_pref_score") or 0), 3),
        },
        "reason": reason or "",
        "preferred_count": len(cfg.get("preferred_topics") or []),
    })


@app.route("/api/daily-pipeline/status", methods=["GET"])
def daily_pipeline_status_api():
    cfg = get_daily_pipeline_config()
    progress_map = {p: dp_platform_progress(p) for p in HOTSPOT_PUBLISH_PLATFORMS}
    state = get_daily_pipeline_state()
    published_dates = state.get("last_publish_date_by_platform") or {}
    tasks = []
    for platform in HOTSPOT_PUBLISH_PLATFORMS:
        task = dp_task_config(platform, cfg)
        task["progress"] = progress_map[platform]
        task["last_publish_date"] = published_dates.get(platform) or ""
        login = dp_platform_login(platform)
        task["login_ok"] = login["ok"]
        task["login_txt"] = login["txt"]
        tasks.append(task)
    return jsonify({
        "config": cfg,
        "tasks": tasks,
        "state": state,
        "running": {"drafting": DP_RUN["drafting"], "publishing": DP_RUN["publishing"]},
        "draft_progress": _dp_progress_snapshot("draft"),
        "publish_progress": _dp_progress_snapshot("publish"),
        # 内存里没有（服务刚重启）就回退到落库的快照，界面上那行「上次成稿」不至于空掉
        "last_draft": DP_RUN["last_draft"] or _dp_load_last_run("draft"),
        "last_publish": DP_RUN["last_publish"] or _dp_load_last_run("publish"),
        "progress": [progress_map[p] for p in cfg["platforms"]],
        "drafts": dp_drafted_rows(),
    })


@app.route("/api/daily-pipeline/history", methods=["GET"])
def daily_pipeline_history_api():
    """任务行下钻用的发布历史：某平台全部队列记录（含已成稿）。

    单独开接口而不是塞进 /status：/status 每轮要逐平台统计今日篇数、拉待发清单，
    已经在 2 秒轮询里跑；历史是点开才看的、一次几十行带 join，不能挂在轮询上。
    """
    platform = (request.args.get("platform") or "").strip()
    if platform not in HOTSPOT_PUBLISH_PLATFORMS:
        return jsonify({"ok": False, "msg": "未知平台：%s" % (platform or "(空)")}), 400
    return jsonify({
        "ok": True,
        "platform": platform,
        "platform_label": hotspot_publish_platform_name(platform),
        "items": dp_history_rows(platform, request.args.get("limit")),
    })


@app.route("/api/daily-pipeline/progress", methods=["GET"])
def daily_pipeline_progress_api():
    """轻量进度快照：前端按秒轮询画进度条。

    单独开这个接口而不是复用 /status —— 那边要逐平台统计今日篇数、还要拉待发稿清单，
    跑在 2 秒一次的频率上太浪费；这里全是内存里的状态，不碰库。
    """
    return jsonify({
        "ok": True,
        "running": {"drafting": DP_RUN["drafting"], "publishing": DP_RUN["publishing"]},
        "draft": _dp_progress_snapshot("draft"),
        "publish": _dp_progress_snapshot("publish"),
    })


@app.route("/api/daily-pipeline/sources", methods=["GET"])
def daily_pipeline_sources_api():
    """编辑弹窗里的「热榜源」选择器：可用源清单（带栏目，供分组）+ 方向预设。

    和 /api/newsnow/sources 的区别：那边是给热点 tab 用的（含 redirect 占位项），
    这里只回可选题的真实源，并附带 DP_SOURCE_PRESETS（点一下勾一整组）。
    """
    try:
        # redirect 是占位项、disabled 是 NewsNow 已标记不可用的源，两者都选不了，直接不列
        sources = [s for s in _load_newsnow_sources()
                   if not s.get("redirect") and not s.get("disabled")]
    except Exception as exc:
        app_log("warn", "daily_pipeline.sources_api_failed", error=str(exc))
        sources = []
    try:
        smap = _newsnow_source_map()
    except Exception:
        smap = {}
    presets = []
    for preset in DP_SOURCE_PRESETS:
        # 预设里写的是人话 id（bilibili/36kr…），这里跟 redirect 落到真正取数的源，
        # 保证「点一下勾一整组」勾上的 id 和源列表里的 id 完全一致（否则点了不亮）
        ids = []
        for sid in preset["sources"]:
            rid, _src = _dp_resolve_source_id(sid, smap)
            if rid and rid not in ids:
                ids.append(rid)
        if ids:
            presets.append(dict(preset, sources=ids, count=len(ids)))
    return jsonify({"ok": True, "sources": sources, "presets": presets, "max": DP_MAX_SOURCES})


@app.route("/api/daily-pipeline/refresh-hotspots", methods=["POST"])
def daily_pipeline_refresh_hotspots_api():
    """手动刷一把热榜进库（后台线程跑，接口立刻返回）；编辑任务里「刷新热点」用。"""
    data = request.get_json(silent=True) or {}
    raw = data.get("sources")
    sources = _dp_sanitize_sources(raw) if raw else None
    threading.Thread(target=_dp_refresh_hotspots,
                     kwargs={"sources": sources, "force": True}, daemon=True).start()
    return jsonify({"ok": True, "started": True, "sources": sources or []})


@app.route("/api/daily-pipeline/draft-now", methods=["POST"])
def daily_pipeline_draft_now_api():
    """手动成稿。

    payload:
        platform: 只成这一个平台（不给则所有开着的平台）。
        force:    >0 时忽略当天篇数配额，至少再成这么多篇。界面在「配额已满、
                  用户仍要换一篇」时传 1；定时循环永远不传。
        replace:  先作废该平台当前的待发存稿再成新的（「这篇主题我不满意，换一篇」）。
    """
    if DP_RUN["drafting"]:
        return jsonify({"ok": False, "error": "成稿任务正在跑"}), 409
    data = request.get_json(silent=True) or {}
    platform = str(data.get("platform") or "").strip()
    platforms = [platform] if platform in HOTSPOT_PUBLISH_PLATFORMS else None
    try:
        force = max(0, int(data.get("force") or 0))
    except Exception:
        force = 0
    replace = bool(data.get("replace"))
    threading.Thread(target=_dp_try_draft,
                     args=(platforms, True, force, replace), daemon=True).start()
    return jsonify({"ok": True, "started": True, "force": force, "replace": replace})


@app.route("/api/daily-pipeline/discard-drafted", methods=["POST"])
def daily_pipeline_discard_drafted_api():
    """作废一篇待发存稿（不想要的主题，别让它排到队首被发出去）。

    payload: {queue_id} 或 {platform}（给 platform 就把该平台所有待发存稿一起作废）。
    """
    data = request.get_json(silent=True) or {}
    queue_id = data.get("queue_id")
    if queue_id is not None:
        if not discard_drafted_row(queue_id, reason="手动作废（界面操作）"):
            return jsonify({"ok": False, "error": "这篇不是待发存稿，可能已经被处理过了"}), 400
        return jsonify({"ok": True, "discarded": 1})
    platform = str(data.get("platform") or "").strip()
    if platform not in HOTSPOT_PUBLISH_PLATFORMS:
        return jsonify({"ok": False, "error": "platform_required"}), 400
    dropped = _dp_discard_drafted([platform], reason="手动作废（界面操作）")
    return jsonify({"ok": True, "discarded": len(dropped), "details": dropped})


@app.route("/api/daily-pipeline/publish-now", methods=["POST"])
def daily_pipeline_publish_now_api():
    if DP_RUN["publishing"]:
        return jsonify({"ok": False, "error": "发布任务正在跑"}), 409
    data = request.get_json(silent=True) or {}
    limit = data.get("limit")
    try:
        limit = int(limit) if limit is not None else None
    except Exception:
        limit = None
    platform = str(data.get("platform") or "").strip()
    platforms = [platform] if platform in HOTSPOT_PUBLISH_PLATFORMS else None
    threading.Thread(target=_dp_try_publish, args=(limit, platforms, True), daemon=True).start()
    return jsonify({"ok": True, "started": True})

