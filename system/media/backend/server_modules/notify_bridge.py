# -*- coding: utf-8 -*-
"""配置中心「通知」页：代理工作台通知中枢（:58990）的配置 / 状态 / 流水。

为什么要在服务端代理，而不是前端直连:
    通知中枢挂在**工作台主进程**上（127.0.0.1:58990），与媒体中心（58005）跨源，
    浏览器直接 fetch 会被 CORS 拦下来；这里只转发本页用到的那几个路径。

为什么频率只有一份配置:
    推送策略（总开关 / 免打扰 / 限流 / 去重 / 事件开关）是**整个工作台共用**的，
    唯一来源是 data/setting/notify.json（见 system/notify/config.py）。本页只编辑
    这一份，不再另建媒体私有的频率配置 —— 两套限制并存的话，用户永远猜不出来
    是哪一条把卡片吃掉了。

    事件级频率（每条事件自己的「每小时上限 / 最小间隔」）也写在同一份的 events
    表里、由中枢 hub._allow 执行，所以被它拦下的记录同样会出现在「推送历史」里；
    本模块只负责把这两个数字透传下去（下钻面板编辑 → 白名单校验 → 中枢保存）。

    媒体自己投递的事件在 daily_pipeline._dp_notify（app="media"），
    所以「事件开关」只列 media.* 这几条，其它应用（热榜日报、待办提醒…）的事件
    不在这里改；保存时也只写 media.* 的键，其余事件原样保留。
"""
import json
import re
import urllib.request
from urllib.error import HTTPError

NOTIFY_BASE = "http://127.0.0.1:58990"
# 绕开代理直连：本机 urllib 会读 HTTP_PROXY，127.0.0.1 被劫持到死代理就会误报「中枢没运行」
_notify_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 媒体中心投递的事件（key, 页面上的名字, 默认级别），与 daily_pipeline / xhs_fav 一一对应
MEDIA_NOTIFY_EVENTS = (
    ("media.drafted", "成稿完成（待发稿审批）", "info"),
    ("media.published", "定时发布完成", "info"),
    ("media.login_required", "平台登录失效", "error"),
    ("media.xhs_fav_login", "小红书收藏登录恢复", "error"),
)

_CHANNEL_LABELS = {
    "feishu_app": "飞书自建应用",
    "feishu_webhook": "飞书自定义机器人",
    "local": "仅桌面通知",
}

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _notify_call(method, path, body=None, timeout=15):
    """转发一次请求。返回 (data, None)；出错返回 (None, 说明)。

    中枢的 /test 失败时会返回 502 + JSON 正文，所以 HTTPError 也要把正文读出来，
    不能只当网络错误。
    """
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(NOTIFY_BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json; charset=utf-8")
    try:
        with _notify_opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace") or "{}"), None
    except HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8", errors="replace") or "{}"), None
        except Exception:                                        # noqa: BLE001
            return None, "HTTP %s" % exc.code
    except Exception as exc:                                     # noqa: BLE001
        return None, "%s: %s" % (type(exc).__name__, exc)


def _hhmm(value, fallback):
    text = str(value or "").strip()
    return text if _HHMM_RE.match(text) else fallback


def _int_range(value, low, high, fallback):
    try:
        num = int(value)
    except (TypeError, ValueError):
        return fallback
    return min(max(num, low), high)


def _events_view(config):
    """把中枢 events 表里媒体那几条挑出来，配合默认值给前端。"""
    table = config.get("events") if isinstance(config.get("events"), dict) else {}
    out = []
    for key, label, default_level in MEDIA_NOTIFY_EVENTS:
        item = table.get(key) if isinstance(table.get(key), dict) else {}
        level = (item.get("level") or default_level)
        out.append({
            "key": key,
            "label": label,
            "enabled": bool(item.get("enabled", True)),
            "level": level if level in ("info", "error") else default_level,
            # 事件级频率（0 = 不限）：下钻面板里编辑，执行在中枢 hub._allow
            "per_hour": _int_range(item.get("per_hour"), 0, 240, 0),
            "min_interval_minutes": _int_range(item.get("min_interval_minutes"), 0, 1440, 0),
            "registered": key in table,      # 中枢配置里是否已经有这条，便于排查
        })
    return out


def _media_only(items):
    """只留媒体中心的流水：app=media 或 media.* 事件（含小红书收藏那条）。"""
    out = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        if (it.get("app") or "") == "media" or (it.get("event") or "").startswith("media."):
            out.append(it)
    return out


@app.route("/api/notify/panel", methods=["GET"])
def notify_panel_api():
    """配置页首屏：中枢配置 + 运行状态 + 最近流水，一次取回。"""
    cfg_res, err = _notify_call("GET", "/api/notify/config")
    if err:
        return jsonify({"ok": False, "available": False, "hub_error": err,
                        "msg": "通知中枢没运行（工作台主进程 %s）" % NOTIFY_BASE})
    config = (cfg_res or {}).get("config") or {}
    st_res, st_err = _notify_call("GET", "/api/notify/status")
    log_res, log_err = _notify_call("GET", "/api/notify/log?n=200")
    status = st_res or {}
    status["channel_label"] = _CHANNEL_LABELS.get(status.get("channel") or "",
                                                  status.get("channel") or "未配置")
    return jsonify({
        "ok": True,
        "available": True,
        "hub_error": "",
        "config": config,
        "status": status,
        "status_error": st_err or "",
        "events": _events_view(config),
        "log": _media_only((log_res or {}).get("items") or []),
        "log_error": log_err or "",
    })


@app.route("/api/notify/config", methods=["POST"])
def notify_save_config_api():
    """合并式保存中枢配置，只接受本页展示的键。

    白名单是必须的：面板返回的 config 里 app_secret 已经打码，前端把整份回传
    就等于拿打码值覆盖真凭证。所以前端只能提交 enabled / quiet_hours /
    rate_limit / events(media.*) 四块，其余键由中枢原样保留。
    """
    data = request.get_json(silent=True) or {}
    patch = {}
    if "enabled" in data:
        patch["enabled"] = bool(data.get("enabled"))
    quiet = data.get("quiet_hours")
    if isinstance(quiet, dict):
        patch["quiet_hours"] = {
            "enabled": bool(quiet.get("enabled", True)),
            "start": _hhmm(quiet.get("start"), "23:00"),
            "end": _hhmm(quiet.get("end"), "07:30"),
            "digest_at": _hhmm(quiet.get("digest_at"), "08:00"),
        }
    lim = data.get("rate_limit")
    if isinstance(lim, dict):
        patch["rate_limit"] = {
            "per_hour": _int_range(lim.get("per_hour"), 0, 240, 12),
            "per_app_per_hour": _int_range(lim.get("per_app_per_hour"), 0, 240, 8),
            "dedup_seconds": _int_range(lim.get("dedup_seconds"), 0, 86400, 600),
        }
    events = data.get("events")
    if isinstance(events, dict):
        media_events = {}
        for key, _label, default_level in MEDIA_NOTIFY_EVENTS:
            item = events.get(key)
            if not isinstance(item, dict):
                continue
            level = item.get("level") or default_level
            media_events[key] = {
                "enabled": bool(item.get("enabled", True)),
                "level": level if level in ("info", "error") else default_level,
                # 事件级频率：0 = 不限。夹范围防止前端传超界值时中枢存进去炸计数。
                "per_hour": _int_range(item.get("per_hour"), 0, 240, 0),
                "min_interval_minutes": _int_range(item.get("min_interval_minutes"), 0, 1440, 0),
            }
        if media_events:
            patch["events"] = media_events
    if not patch:
        return jsonify({"ok": False, "msg": "没有可保存的字段"}), 400

    res, err = _notify_call("POST", "/api/notify/config", patch)
    if err:
        return jsonify({"ok": False, "msg": "通知中枢没运行（%s）" % err}), 503
    if not (res or {}).get("ok"):
        return jsonify({"ok": False, "msg": (res or {}).get("msg") or "保存失败"}), 400
    config = (res or {}).get("config") or {}
    return jsonify({"ok": True, "msg": "通知配置已保存",
                    "config": config, "events": _events_view(config)})


@app.route("/api/notify/log", methods=["GET"])
def notify_log_api():
    """推送流水。scope=media（默认）只看媒体事件，scope=all 看整个工作台。"""
    try:
        n = int(request.args.get("n") or 200)
    except (TypeError, ValueError):
        n = 200
    n = min(max(n, 1), 500)
    scope = (request.args.get("scope") or "media").strip().lower()
    # 只看媒体时要先多取一些再筛，否则 200 条里可能一条媒体记录都没有
    res, err = _notify_call("GET", "/api/notify/log?n=%d" % (500 if scope != "all" else n))
    if err:
        return jsonify({"ok": False, "available": False, "items": [], "scope": scope,
                        "msg": "通知中枢没运行（%s）" % err})
    items = (res or {}).get("items") or []
    if scope != "all":
        items = _media_only(items)[:n]
    return jsonify({"ok": True, "available": True, "items": items, "scope": scope})


@app.route("/api/notify/test", methods=["POST"])
def notify_test_api():
    """同步发一张测试卡片。走中枢的 /test，免打扰和限流都不拦（见 hub._handle_force）。"""
    res, err = _notify_call("POST", "/api/notify/test",
                            {"title": "媒体中心 · 测试推送",
                             "note": "来自媒体中心 · 配置中心 · 通知"}, timeout=30)
    if err:
        return jsonify({"ok": False, "msg": "通知中枢没运行（%s）" % err}), 503
    ok = bool((res or {}).get("ok"))
    msg = (res or {}).get("msg") or ("已发送" if ok else "发送失败")
    return jsonify({"ok": ok, "msg": msg}), (200 if ok else 502)
