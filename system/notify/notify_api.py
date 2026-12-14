# -*- coding: utf-8 -*-
"""通知中枢 · HTTP 蓝图（挂在工作台主进程 /api/notify 下）

接口一览::

    POST /api/notify/event    子应用投递事件（异步，立刻返回）
    POST /api/notify/send     子应用请求**同步**发一张卡（用户当场点的按钮走这条）
    POST /api/notify/action   飞书按钮回调进来的动作（需 X-Notify-Token）
    POST /api/notify/test     同步发一张测试卡片（设置页「测试推送」）
    POST /api/notify/probe    探通道凭证（不发消息）
    GET  /api/notify/chats    列出机器人所在群（自动填 chat_id）
    GET  /api/notify/status   渠道/队列/限流/最近一次结果
    GET  /api/notify/log      最近的通知流水
    GET  /api/notify/config   读配置（app_secret 打码）
    POST /api/notify/config   合并式保存配置

安全：主进程有统一鉴权网关（server.py 的 ``_auth_guard``），**所有接口都要登录**，
非本机会话只能访问移动端白名单。三个「内部投递口」（``/event``、``/send``、``/action``）
额外给**本机回环**开了口子 —— 它们的调用方是独立进程（待办/媒体/热点…），
拿不到浏览器的会话 Cookie；不放行的话整个通知子系统会被 401 挡死
（症状：子应用日志里只有一行 HTTPError，业务侧毫无察觉）。
网关只放本机、不放远端，理由与 ``/api/obs/`` 那一节相同：本机进程本来就能直连
各子应用端口，没有新增暴露面。``/action``（能触发发布/完成待办）即使从本机进来，
仍要过蓝图自己的 ``X-Notify-Token`` 校验。

其余接口（config/status/log/test/…）一律要正常会话 —— 它们会暴露密钥或能主动发卡。
"""
from __future__ import annotations

import hmac
import json
import urllib.request

from flask import Blueprint, jsonify, request

from . import cards as cards_mod
from . import config, feishu, hub

bp = Blueprint("notify", __name__)

_SECRET_FIELDS = ("app_secret",)


def _mask(cfg):
    """回给前端时把密钥打码 —— 设置页只需要知道「填过没有」。"""
    out = dict(cfg)
    fs = dict(out.get("feishu") or {})
    for field in _SECRET_FIELDS:
        value = fs.get(field) or ""
        fs[field] = ("*" * 8 + value[-4:]) if len(value) > 4 else ("*" * len(value))
        fs[field + "_set"] = bool(value)
    out["feishu"] = fs
    out.pop("secret", None)
    out["secret_set"] = True
    return out


def _clean_patch(patch):
    """丢掉打码值，别把 ``********abcd`` 当新密钥存回去。"""
    if not isinstance(patch, dict):
        return {}
    fs = patch.get("feishu")
    if isinstance(fs, dict):
        fs = dict(fs)
        for field in _SECRET_FIELDS:
            value = fs.get(field)
            if isinstance(value, str) and value.startswith("*"):
                fs.pop(field, None)
        patch = dict(patch)
        patch["feishu"] = fs
    return patch


@bp.route("/event", methods=["POST"])
def api_event():
    payload = request.get_json(silent=True) or {}
    ok, msg = hub.submit(payload)
    return jsonify({"ok": ok, "msg": msg}), (200 if ok else 400)


@bp.route("/send", methods=["POST"])
def api_send():
    """子应用请求**同步**发一张卡，并直接返回发送结果。

    与 ``/event`` 的分工：
        - ``/event``  异步入队，业务事件走它。策略层（免打扰/限流/去重）统一管。
        - ``/send``   同步直发，**用户当场点的按钮**走它。

    为什么用户点的按钮要单独一条路：用户在电脑前点了铃铛，期待的是「现在这条
    飞书消息已经在路上了」。走 /event 的话，免打扰时段（23:00-07:30）会被攒到
    次日 08:00 才发出去 —— 对「测试/确认」类按钮等于没反应；而且 /event 只能
    说「已入队」，发失败与否是异步的，前端没法如实告诉用户。

    这里不读策略层是**有意的**：它等价于中枢的 force 通道（见 hub._handle_force），
    只服务于「人刚点了按钮」这个场景。
    """
    body = request.get_json(silent=True) or {}
    data = body.get("data")
    payload = {
        "app": (body.get("app") or "notify"),
        "event": (body.get("event") or "test"),
        "level": (body.get("level") or "info"),
        "template": (body.get("template") or "generic"),
        "title": (body.get("title") or "工作台通知"),
        "data": data if isinstance(data, dict) else {},
    }
    ok, detail = hub.send_now(payload)
    return jsonify({"ok": ok, "msg": detail}), (200 if ok else 502)


@bp.route("/action", methods=["POST"])
def api_action():
    got = request.headers.get("X-Notify-Token") or ""
    want = config.secret()
    if not want or not hmac.compare_digest(got.encode("utf-8"), want.encode("utf-8")):
        return jsonify({"ok": False, "msg": "口令不对"}), 403
    body = request.get_json(silent=True) or {}
    ok, msg, card = hub.handle_action(body.get("value") or body.get("action") or {},
                                      body.get("operator"))
    return jsonify({"ok": ok, "msg": msg, "card": card}), (200 if ok else 400)


@bp.route("/test", methods=["POST"])
def api_test():
    cfg = config.load()
    if not cfg.get("enabled", True):
        return jsonify({"ok": False, "msg": "通知中枢已关闭（enabled=false）"}), 400
    ready, why = config.channel_ready(cfg)
    if not ready:
        return jsonify({"ok": False, "msg": "渠道没配好：%s" % why}), 400
    body = request.get_json(silent=True) or {}
    # 允许指定模板与数据：设置页「测试推送」不带这两个字段，仍走原来的 test 卡；
    # 本地联调可以直接 POST {"template": "stock_curve", "data": {...}} 先看效果。
    template = (body.get("template") or "test").strip() or "test"
    data = body.get("data")
    if not isinstance(data, dict):
        data = {"channel": cfg.get("channel"), "channel_label": why,
                "note": (body.get("note") or "").strip()}
    ok, detail = hub.send_now({
        "app": "notify", "event": "test", "level": "info",
        "template": template,
        "title": (body.get("title") or "工作台测试推送").strip(),
        "data": data,
    })
    return jsonify({"ok": ok, "msg": detail}), (200 if ok else 502)


@bp.route("/probe", methods=["POST"])
def api_probe():
    ok, detail = feishu.probe(config.load())
    return jsonify({"ok": ok, "msg": detail}), (200 if ok else 400)


@bp.route("/probe_action", methods=["POST"])
def api_probe_action():
    """发一张「按钮链路自检」卡：上面的按钮无副作用（只回时间戳）。

    用来单独验证「手机上点按钮 → 长连接 → 工作台 → toast 回显」这条入站链路，
    不必拿「立即发布」这种会真发内容的业务按钮去冒险。
    """
    cfg = config.load()
    if not cfg.get("enabled", True):
        return jsonify({"ok": False, "msg": "通知中枢已关闭（enabled=false）"}), 400
    ready, why = config.channel_ready(cfg)
    if not ready:
        return jsonify({"ok": False, "msg": "渠道没配好：%s" % why}), 400
    ok, detail = hub.send_now({
        "app": "notify", "event": "test", "level": "info",
        "template": "action_probe", "title": "按钮链路自检",
        "data": {"channel": cfg.get("channel"), "channel_label": why},
    })
    return jsonify({"ok": ok, "msg": detail}), (200 if ok else 502)


@bp.route("/chats", methods=["GET"])
def api_chats():
    ok, data = feishu.list_chats(config.load())
    if not ok:
        return jsonify({"ok": False, "msg": data.get("detail"), "hint": data.get("hint")}), 502
    return jsonify({"ok": True, **data})


@bp.route("/bot_info", methods=["GET"])
def api_bot_info():
    """看这个自建应用的机器人长什么样（名字/头像/是否启用）—— 拉进群时用来认它。"""
    ok, data = feishu.bot_info(config.load())
    if not ok:
        return jsonify({"ok": False, "msg": data.get("detail")}), 502
    return jsonify({"ok": True, **data})


@bp.route("/status", methods=["GET"])
def api_status():
    return jsonify(hub.status())


@bp.route("/log", methods=["GET"])
def api_log():
    try:
        n = int(request.args.get("n") or 100)
    except ValueError:
        n = 100
    return jsonify({"ok": True, "items": hub.log_tail(n)})


@bp.route("/config", methods=["GET", "POST"])
def api_config():
    if request.method == "GET":
        return jsonify({"ok": True, "config": _mask(config.load())})
    patch = _clean_patch(request.get_json(silent=True) or {})
    try:
        cfg = config.save(patch)
    except Exception as exc:                                     # noqa: BLE001
        return jsonify({"ok": False, "msg": "%s: %s" % (type(exc).__name__, exc)}), 400
    return jsonify({"ok": True, "config": _mask(cfg),
                    "channel_ready": config.channel_ready(cfg)[0]})


@bp.route("/preview", methods=["POST"])
def api_preview():
    """给定模板与数据，返回卡片 JSON（设置页预览 / 排障用）。"""
    body = request.get_json(silent=True) or {}
    data = dict(body.get("data") or {})
    data.setdefault("mobile_url", hub.mobile_url())
    return jsonify({"ok": True,
                    "card": cards_mod.build(body.get("template") or "generic", data)})


# ── 子应用回环代理 ──────────────────────────────────────────────────────────
# 设置页在工作台页面（:58990）里，直接 fetch 子应用（:58011 / :58013）是跨源、会被浏览器拦。
# 所以照 /api/m/todo 的模子，在主进程做一层**只读 + 只允许这几个路径**的回环代理。
HOTLIST = "http://127.0.0.1:58011"
FEISHU = "http://127.0.0.1:58013"
# 必须绕代理：本机进程的 urllib 会读环境变量里的 HTTP_PROXY，
# 127.0.0.1 会被劫持到死代理上（表现为「应用没运行」的误报）。
_opener_noproxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _loopback(method, base, path, timeout=15, body=None):
    url = "%s%s" % (base, path)
    data = json.dumps(body or {}).encode("utf-8") if method == "POST" else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json; charset=utf-8")
    try:
        with _opener_noproxy.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace") or "{}"), None
    except Exception as exc:                                     # noqa: BLE001
        return None, "%s: %s" % (type(exc).__name__, exc)


@bp.route("/hotlist_status", methods=["GET"])
def api_hotlist_status():
    data, err = _loopback("GET", HOTLIST, "/api/newsnow/push/status")
    if err:
        return jsonify({"ok": False, "msg": "热点应用没运行？(%s)" % err}), 503
    return jsonify({"ok": True, **data})


@bp.route("/hotlist_run", methods=["POST"])
def api_hotlist_run():
    data, err = _loopback("POST", HOTLIST, "/api/newsnow/push/run")
    if err:
        return jsonify({"ok": False, "msg": "热点应用没运行？(%s)" % err}), 503
    return jsonify({"ok": True, **(data or {})})


@bp.route("/feishu_status", methods=["GET"])
def api_feishu_status():
    """飞书桥（:58013）的长连接状态。桥没跑就回 running=false，不算 5xx ——
    设置页要能区分「桥没启动」和「桥启动但没连上」。"""
    data, err = _loopback("GET", FEISHU, "/api/feishu/status", timeout=6)
    if err:
        return jsonify({"ok": False, "running": False,
                        "msg": "飞书桥没运行（%s）" % err})
    return jsonify({"ok": True, "running": True, **(data or {})})


@bp.route("/feishu_reload", methods=["POST"])
def api_feishu_reload():
    data, err = _loopback("POST", FEISHU, "/api/feishu/reload", timeout=20)
    if err:
        return jsonify({"ok": False, "msg": "飞书桥没运行（%s）" % err}), 503
    return jsonify({"ok": True, **(data or {})})


@bp.route("/feishu_simulate", methods=["POST"])
def api_feishu_simulate():
    """离线喂一个假卡片回调，验证「桥 → 白名单 → 动作白名单 → 子应用」整条链路。"""
    body = request.get_json(silent=True) or {}
    data, err = _loopback("POST", FEISHU, "/api/feishu/simulate", timeout=30, body=body)
    if err:
        return jsonify({"ok": False, "msg": "飞书桥没运行（%s）" % err}), 503
    return jsonify({"ok": True, **(data or {})})


hub.ensure_worker()
