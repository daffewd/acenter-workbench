# -*- coding: utf-8 -*-
"""通知中枢（notify）· 配置读写

配置唯一来源：``data/setting/notify.json``

为什么单独放一个文件、而不是散在各应用里：
    推送策略（免打扰 / 限流 / 去重 / 渠道）是**跨应用**的，
    如果每个应用各存一份，用户改一次免打扰得改五处。
    这里集中一份，设置页只编辑这一处；各应用只管「投递事件」。

读盘策略：带 mtime 缓存 —— 改文件即时生效，**不需要重启主进程**。
"""
from __future__ import annotations

import copy
import json
import os
import secrets
import threading

BASE_DIR=
CONFIG_PATH=

# 通知中心默认配置。用途：
#   1. 首次运行落盘，用户有个可编辑的模板；
#   2. 读盘时做**深合并**，用户手改漏了字段也不会 KeyError（老配置照样能跑）。
DEFAULT_CONFIG = {
    "enabled": True,
    # feishu_app（自建应用，支持按钮回调）| feishu_webhook（自定义机器人，只能单向）| local（仅桌面通知）
    "channel": "local",
    "feishu": {
        "app_id": "",
        "app_secret": "",
        "chat_id": "",
        "receive_id_type": "chat_id",      # chat_id | open_id | user_id | email
        "webhook_url": "",                 # 自定义机器人 Webhook（channel=feishu_webhook 时用）
        # 只有这些 open_id 点的按钮才认。留空 = 不校验（仅建议在单人群里这么用）
        "allow_open_ids": [],
        # 出站是否强制绕过系统代理。
        # 本机有 Clash 一类代理时，open.feishu.cn 走代理容易 502/EOF；默认直连。
        # 若你的网络必须经代理才能出网，把它改成 false。
        "bypass_proxy": True,
        "api_base": "https://open.feishu.cn",
    },
    # 卡片上「打开工作台」按钮跳到哪。留空则自动探测本机局域网 IP（<IP>:58990/m）
    "mobile_url": "",
    "quiet_hours": {
        "enabled": True,
        "start": "23:00",                  # 免打扰开始
        "end": "07:30",                    # 免打扰结束
        "digest_at": "08:00",              # 免打扰期间攒下的事件，到这个点合成一条发出
    },
    "rate_limit": {
        # 全局与单应用的安全网。注意：媒体成稿是「一个平台一张卡片」，
        # 四个平台一轮就是 4 张 —— per_app 设太小会把第 4 张直接吃掉，
        # 所以这里留够余量，细粒度的频率由各应用自己控制
        # （热点推送有 hotlist.max_per_hour）。
        "per_hour": 12,
        "per_app_per_hour": 8,
        "dedup_seconds": 600,              # 同 dedup_key 在这个窗口内只发一次
    },
    # 事件开关。没登记的 event 走 use_default（默认放行），避免新事件被静默吞掉。
    # 每条事件可另加两个可选频率键（0 = 不限），由 hub 在「去重之后、error 插队之前」执行，
    # 所以 error 级也吃这两个限制 —— 登录二维码那种每轮换去重键、容易刷屏的事件靠它兜住：
    #   per_hour               该事件每小时的发送上限
    #   min_interval_minutes   同一事件两次发送之间的最小间隔（分钟）
    "events": {
        "media.drafted": {"enabled": True, "level": "info",
                          "per_hour": 0, "min_interval_minutes": 0},
        "media.published": {"enabled": True, "level": "info",
                            "per_hour": 0, "min_interval_minutes": 0},
        "media.login_required": {"enabled": True, "level": "error",
                                 "per_hour": 0, "min_interval_minutes": 0},
        # 小红书收藏同步：登录过期 → 直接把二维码推到飞书（error 级不受免打扰/限流拦）
        "media.xhs_fav_login": {"enabled": True, "level": "error",
                                "per_hour": 0, "min_interval_minutes": 0},
        "hotlist.digest": {"enabled": True, "level": "info"},
        "todo.daily_reminder": {"enabled": True, "level": "info"},
        # 单条待办的 🔔 提醒：用户点了铃铛的那几条，到期时各推一张卡。
        # 限流放在事件级（每小时 6 条、最少隔 2 分钟）—— 开了很多铃铛时，
        # 到期日集中爆发不该把飞书刷屏，但也不能一条都不给（间隔拉太长等于没提醒）。
        "todo.task_remind": {"enabled": True, "level": "info",
                             "per_hour": 6, "min_interval_minutes": 2},
        # 运维自检：应用掉线 / 基础服务不可用 / 死信 / 审计失败 / 磁盘告警，
        # 一轮扫描合成一张卡，按天去重（不是每轮都推）
        "ops.alert": {"enabled": True, "level": "warn",
                      "per_hour": 2, "min_interval_minutes": 30},
        # 每日自动备份结果：成功 info、失败 error
        "ops.backup": {"enabled": True, "level": "info",
                       "per_hour": 0, "min_interval_minutes": 0},
        # 情报采集高分速递：一轮采集最多一张卡，只推新出现的高相关度条目
        "ingest.high_score": {"enabled": True, "level": "info",
                              "per_hour": 3, "min_interval_minutes": 20},
        # 新设备登录提醒：同一设备同一天只推一次
        "auth.new_device": {"enabled": True, "level": "warn",
                            "per_hour": 0, "min_interval_minutes": 0},
        # 羊毛看板：临近截止的免费额度/优惠（去重键里带 deal_id 与剩余天数，
        # 同一条目同一天只推一次；一天里多单到期也不刷屏 —— 每小时 3 条上限）
        "wool.deal_expiring": {"enabled": True, "level": "info",
                               "per_hour": 3, "min_interval_minutes": 10},
        "wool.deal_verified": {"enabled": True, "level": "info",
                               "per_hour": 3, "min_interval_minutes": 5},
        "wool.ledger_confirmed": {"enabled": True, "level": "info",
                                  "per_hour": 3, "min_interval_minutes": 5},
        "test": {"enabled": True, "level": "info"},
    },
    "use_default": {"enabled": True},
    # 待办每日提醒：todo 服务到点汇总「逾期 + 今日到期」投一条事件。
    # enabled=false 直接不发；既无逾期也无今日到期时当天静默（发了也是空提醒）。
    "todo": {"enabled": True, "reminder_at": "08:10"},
    # 发帖审批：notify_only = 到点照发，卡片只是让你能提前干预（默认，零风险）
    #           gate        = 没批准就不发（尚未实现，见 方案文档 P4）
    "media_approval": {"mode": "notify_only", "remind_before_min": 15},
    "hotlist": {
        "enabled": False,
        "sources": ["weibo", "zhihu", "baidu", "douyin", "toutiao"],
        "keywords": [],
        "top_k": 5,                        # 每个源只看前 N 条
        "max_items": 5,                    # 一张卡片最多列几条
        "interval_minutes": 15,
        "max_per_hour": 4,                 # 热点自己再限一道，避免被热榜刷屏
        "muted": {},                       # {源 id: "YYYY-MM-DD"}，当天不再推这个源
    },
    # 回调接口的共享密钥：由本模块自动生成，飞书桥读同一份配置来签名。
    "secret": "",
}

_lock = threading.Lock()
_cache = {"mtime": 0.0, "data": None}


def _deep_merge(base, override):
    """把 override 合进 base（递归字典合并，override 赢）。"""
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _ensure_file():
    """配置文件不存在就按默认值落盘（含一个随机 secret）。"""
    if os.path.exists(CONFIG_PATH):
        return
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["secret"] = secrets.token_hex(16)
    cfg["_note"] = ("工作台通知中枢配置。channel: feishu_app(自建应用，可点按钮) / "
                    "feishu_webhook(自定义机器人，单向) / local(仅桌面通知)。"
                    "改本文件即时生效，不需要重启工作台。")
    with open(CONFIG_PATH, "w", encoding="utf-8", newline="") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def load():
    """读配置（mtime 缓存）。文件坏了就退回默认值，绝不让通知把它自己的模块拖死。"""
    try:
        mtime = os.path.getmtime(CONFIG_PATH)
    except OSError:
        mtime = 0.0
    with _lock:
        if mtime and mtime == _cache["mtime"] and _cache["data"] is not None:
            return _cache["data"]
    _ensure_file()
    raw = {}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            raw = {}
    except Exception:
        raw = {}
    cfg = _deep_merge(DEFAULT_CONFIG, raw)
    if not (cfg.get("secret") or "").strip():
        cfg["secret"] = secrets.token_hex(16)
        _save_raw(raw, cfg["secret"])
    try:
        mtime = os.path.getmtime(CONFIG_PATH)
    except OSError:
        mtime = 0.0
    with _lock:
        _cache["mtime"], _cache["data"] = mtime, cfg
    return cfg


def _save_raw(raw, secret=None):
    """原样写回（保留用户在文件里的注释性字段如 _note）。"""
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    if secret is not None:
        raw = dict(raw or {})
        raw["secret"] = secret
    with open(CONFIG_PATH, "w", encoding="utf-8", newline="") as f:
        json.dump(raw, f, ensure_ascii=False, indent=2)


def save(patch):
    """合并式保存：只覆盖提交上来的键，未提交的保留。"""
    cfg = load()
    merged = _deep_merge(cfg, patch or {})
    merged.pop("_note", None)
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8", newline="") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
    with _lock:
        _cache["mtime"], _cache["data"] = 0.0, None      # 失效缓存，下次强制重读
    return load()


def event_policy(event):
    """某个事件的开关与级别。未登记的事件走 use_default（默认放行）。"""
    cfg = load()
    table = cfg.get("events") or {}
    if event in table and isinstance(table[event], dict):
        item = dict(table[event])
    else:
        item = dict(cfg.get("use_default") or {"enabled": True})
    item.setdefault("enabled", True)
    item.setdefault("level", "info")
    return item


def secret():
    return (load().get("secret") or "").strip()


def channel_ready(cfg=None):
    """当前渠道的凭证配好了没有。返回 (ok, 说明)。"""
    cfg = cfg or load()
    channel = (cfg.get("channel") or "local").strip()
    fs = cfg.get("feishu") or {}
    if channel == "feishu_app":
        if not (fs.get("app_id") or "").strip():
            return False, "缺少 app_id"
        if not (fs.get("app_secret") or "").strip():
            return False, "缺少 app_secret"
        if not (fs.get("chat_id") or "").strip():
            return False, "缺少 chat_id（把机器人拉进群后填群 ID）"
        return True, "飞书自建应用"
    if channel == "feishu_webhook":
        if not (fs.get("webhook_url") or "").strip():
            return False, "缺少 webhook_url"
        return True, "飞书自定义机器人"
    if channel == "local":
        return True, "仅桌面通知"
    return False, "未知渠道：%s" % channel
