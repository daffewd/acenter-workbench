# -*- coding: utf-8 -*-
"""飞书桥 · 入站长连接（WebSocket）

它只干一件事：**收飞书推来的卡片按钮点击，回传给工作台**。

为什么必须是独立进程、必须用官方 SDK：
    飞书的长连接是一套私有协议（自定义帧 + 心跳 + 鉴权握手），自己照着文档手写
    很容易在版本升级时悄悄失效。官方 ``lark-oapi`` 把它封装好了，但它是第三方包 ——
    而工作台主进程跑在系统 Python 上，**没有**这个包（也不该为了收一条回调去动系统解释器）。
    所以这里单独起一个子应用，自带 venv。

为什么用长连接而不是配公网回调地址：
    工作台跑在个人 PC 上，没有公网 IP、也没有域名。飞书的「使用长连接接收回调」
    明确不需要注册公网域名、不需要配加密策略，只要本机能出网访问 open.feishu.cn ——
    这是整个方案能落地的前提。反过来，自定义机器人的 Webhook 卡片按钮
    **只能跳转 URL、收不到点击**，所以「点一下就能办事」必须走自建应用这条路。

⚠️ 已知限制（飞书的，不是我们的）：
    1. **长连接单实例** —— 同一应用只允许一条，新连接会踢掉旧的。
       所以千万别开两个本服务，也别在别处再起一个同 App 的长连接。
    2. 卡片回调**有效期 14 天**（新版卡片）—— 卡片别挂着不管，每天新发就好。
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request

logger = logging.getLogger("feishu.bridge")

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
NOTIFY_CFG = os.path.join(ROOT, "data", "setting", "notify.json")
ACTION_URL = "http://127.0.0.1:58990/api/notify/action"

# 必须绕代理：本机进程的 urllib 会读环境变量里的 HTTP_PROXY，
# 127.0.0.1 会被劫持到死代理上 —— 表现为「点了按钮没反应」。
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_runtime = {
    "started": False,
    "last_event_at": None,
    "last_event": "",
    "last_action": "",
    "last_action_ok": None,
    "last_error": "",
    "events": 0,
    "actions": 0,
    "client": None,
    "thread": None,
}
_lock = threading.Lock()


# ── 配置 ─────────────────────────────────────────────────────────────────────
def read_config():
    """读 data/setting/notify.json 的飞书段（与通知中枢同一份，避免两处配置漂移）。"""
    raw = {}
    try:
        with open(NOTIFY_CFG, "r", encoding="utf-8") as fh:
            raw = json.load(fh) or {}
    except Exception as exc:                                     # noqa: BLE001
        logger.warning("读 notify.json 失败：%s", exc)
        raw = {}
    fs = raw.get("feishu") if isinstance(raw.get("feishu"), dict) else {}
    allow = [x for x in (fs.get("allow_open_ids") or []) if isinstance(x, str) and x.strip()]
    return {
        "app_id": (fs.get("app_id") or "").strip(),
        "app_secret": (fs.get("app_secret") or "").strip(),
        "allow_open_ids": allow,
        "secret": (raw.get("secret") or "").strip(),
        "enabled": bool(raw.get("enabled", True)),
    }


# ── 工具：把 SDK 对象摊成普通 dict ───────────────────────────────────────────
def _to_plain(obj, depth=0):
    """把 SDK 的 dataclass 递归摊成 dict/list/标量。

    为什么要这么做而不是直接用属性：``lark-oapi`` 的回调对象是**按飞书 schema 生成**的，
    字段层级（``event.operator.operator_id.open_id`` 还是 ``event.operator.open_id``）
    会随 schema 版本变。摊成 dict 之后用「候选路径」去取，比写死属性链抗折腾得多。
    """
    if depth > 8 or obj is None:
        return obj
    if isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, (list, tuple)):
        return [_to_plain(x, depth + 1) for x in obj]
    if isinstance(obj, dict):
        return {k: _to_plain(v, depth + 1) for k, v in obj.items()}
    data = getattr(obj, "__dict__", None)
    if isinstance(data, dict):
        return {k: _to_plain(v, depth + 1) for k, v in data.items() if not k.startswith("_")}
    return str(obj)


def _pick(data, *paths):
    """按候选路径取第一个非空值。path 形如 'event.operator.operator_id.open_id'。"""
    for path in paths:
        node = data
        ok = True
        for part in path.split("."):
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                ok = False
                break
        if ok and node not in (None, "", [], {}):
            return node
    return None


# ── 动作回传 ─────────────────────────────────────────────────────────────────
def forward_action(value, operator):
    """把一次按钮点击交给工作台主进程（它才有动作白名单与子应用调用权）。"""
    payload = {"value": value, "operator": operator}
    cfg = read_config()
    req = urllib.request.Request(
        ACTION_URL, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    if cfg["secret"]:
        req.add_header("X-Notify-Token", cfg["secret"])
    try:
        with _opener.open(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8", errors="replace") or "{}")
        except Exception:                                        # noqa: BLE001
            return {"ok": False, "msg": "工作台返回 HTTP %s" % exc.code}
    except Exception as exc:                                     # noqa: BLE001
        return {"ok": False, "msg": "工作台没在跑？(%s)" % type(exc).__name__}


def _response_cls(lark):
    """拿到「卡片回调响应」的类。

    实测 lark-oapi 1.7.3：类在 ``event.callback.model.p2_card_action_trigger``，
    名为 ``P2CardActionTriggerResponse``（**不在** ``lark.card`` 下 ——
    ``lark.card`` 只有 ``CardActionHandler`` 那套「应用主动出卡片」的东西，容易找错）。
    这里按「先精确路径、再顶层属性」的顺序找，跨版本能兜住。
    """
    try:
        from lark_oapi.event.callback.model.p2_card_action_trigger import (
            P2CardActionTriggerResponse,
        )
        return P2CardActionTriggerResponse
    except Exception:                                            # noqa: BLE001
        pass
    for attr in ("CardActionTriggerResponse", "P2CardActionTriggerResponse"):
        cls = getattr(lark, attr, None)
        if cls is not None:
            return cls
    card_mod = getattr(lark, "card", None)
    for attr in ("CardActionTriggerResponse", "P2CardActionTriggerResponse"):
        cls = getattr(card_mod, attr, None) if card_mod is not None else None
        if cls is not None:
            return cls
    return None


def _build_response(lark, ok, msg, card):
    """构造 SDK 的卡片回调响应（toast + 可选替换卡片）。

    响应结构（1.7.3 的 ``P2CardActionTriggerResponse``）：
        {"toast": {"type": "success|error|info", "content": "..."},
         "card":  {"type": "raw", "data": <整张卡片 JSON>}}   # 只有要换卡时才带

    ``card.type`` 用 ``raw``：表示直接给整张卡片的 JSON（另一种是 ``template``）。
    全都失败就返回 None —— 没有 toast 也比抛异常强（抛异常 = 用户点了没反应还看不到原因）。
    """
    payload = {"toast": {"type": "success" if ok else "error", "content": msg or ""}}
    if card:
        payload["card"] = {"type": "raw", "data": card}
    cls = _response_cls(lark)
    if cls is not None:
        try:
            return cls(payload)
        except Exception as exc:                                 # noqa: BLE001
            logger.warning("构造卡片回调响应失败（dict 方式）：%s", exc)
        try:                                                     # 兜底：先 new 再塞属性
            resp = cls()
            resp.toast = payload["toast"]
            if card:
                resp.card = payload["card"]
            return resp
        except Exception as exc:                                 # noqa: BLE001
            logger.warning("构造卡片回调响应失败（属性方式）：%s", exc)
    return None


# ── 处理一次回调 ─────────────────────────────────────────────────────────────
def handle_card_action(lark, data):
    try:
        plain = _to_plain(data)
        value = _pick(plain,
                      "event.action.value",
                      "event.action.form_value",
                      "action.value")
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                value = {}
        open_id = _pick(plain,
                        "event.operator.operator_id.open_id",
                        "event.operator.open_id",
                        "operator.operator_id.open_id",
                        "operator.open_id")
        name = _pick(plain, "event.operator.name", "operator.name")
        chat_id = _pick(plain, "event.context.open_chat_id", "context.open_chat_id")
        action = (value or {}).get("action") or ""

        with _lock:
            _runtime["events"] += 1
            _runtime["last_event_at"] = datetime.datetime.now().isoformat(timespec="seconds")
            _runtime["last_event"] = "%s by %s (%s)" % (action or "?", name or "-", open_id or "-")
        logger.info("收到卡片回调 action=%s operator=%s chat=%s value=%s",
                    action, open_id, chat_id, json.dumps(value, ensure_ascii=False)[:200])

        cfg = read_config()
        allow = cfg["allow_open_ids"]
        # 白名单校验：只在配了白名单时生效。留空 = 谁都行 ——
        # 这只适合「群里只有你自己」的情况，设置页对此有明确提示。
        if allow and open_id not in allow:
            msg = "只有白名单里的账号能操作（当前 %s）" % (open_id or "未知")
            logger.warning("拒绝非白名单用户的操作：%s", open_id)
            return _build_response(lark, False, msg, None)
        if not action:
            return _build_response(lark, False, "这个按钮没有回传动作数据", None)

        result = forward_action(value, {"open_id": open_id, "name": name})
        ok = bool(result.get("ok"))
        msg = result.get("msg") or ("已执行" if ok else "执行失败")
        with _lock:
            _runtime["actions"] += 1
            _runtime["last_action"] = "%s → %s" % (action, msg)
            _runtime["last_action_ok"] = ok
        return _build_response(lark, ok, msg, result.get("card"))
    except Exception as exc:                                     # noqa: BLE001
        with _lock:
            _runtime["last_error"] = "%s: %s" % (type(exc).__name__, exc)
        logger.exception("处理卡片回调失败")
        try:
            return _build_response(lark, False, "服务端处理失败：%s" % exc, None)
        except Exception:                                        # noqa: BLE001
            return None


# ── 连接线程 ─────────────────────────────────────────────────────────────────
def _run():
    import lark_oapi as lark
    cfg = read_config()
    handler = (lark.EventDispatcherHandler.builder("", "")
               .register_p2_card_action_trigger(
                   lambda data: handle_card_action(lark, data))
               .build())
    client = lark.ws.Client(cfg["app_id"], cfg["app_secret"],
                            event_handler=handler,
                            log_level=lark.LogLevel.INFO)
    with _lock:
        _runtime["client"] = client
        _runtime["last_error"] = ""
    logger.info("飞书长连接开始建立（app_id=%s）", cfg["app_id"])
    try:
        # ⚠️ SDK 的 start() 是**阻塞**的（内部 loop.run_until_complete(_select()) 永不返回），
        # 所以「已连上」不能在这里直接置位，要靠 client._conn 有没有值来判断（见 _is_connected）。
        client.start()
    except BaseException as exc:                                 # noqa: BLE001
        # 凭证错 / 网络不通 / 被别处的同 App 长连接踢掉，都会走到这里。
        with _lock:
            _runtime["last_error"] = "%s: %s" % (type(exc).__name__, exc)
        logger.error("飞书长连接失败：%s", exc)
    finally:
        with _lock:
            _runtime["started"] = False
        logger.warning("飞书长连接线程已结束")


def _is_connected():
    with _lock:
        client = _runtime["client"]
    return bool(client is not None and getattr(client, "_conn", None) is not None)


def start():
    """启动长连接线程。凭证不齐就只记一条日志，不阻断本服务（健康检查还要能应答）。"""
    cfg = read_config()
    if not cfg["app_id"] or not cfg["app_secret"]:
        with _lock:
            _runtime["last_error"] = "缺少 app_id / app_secret（设置 → 通知推送）"
        logger.warning("飞书桥未启动：%s", _runtime["last_error"])
        return False
    with _lock:
        if _runtime["started"] and _runtime["thread"] and _runtime["thread"].is_alive():
            return False
        _runtime["started"] = True
        t = threading.Thread(target=_run, name="feishu-ws", daemon=True)
        _runtime["thread"] = t
    t.start()
    return True


def stop():
    """尽力断开长连接。

    SDK 没有公开的 stop()（``ws.Client`` 只有 ``start`` 一个公开方法），所以只能：
    关掉自动重连 → 断开 → 停掉它那个**模块级事件循环**。循环一停，
    ``start()`` 里的 ``run_until_complete(_select())`` 会抛 RuntimeError，
    那个 ws 线程便随之结束。

    返回 ``(ok, note)``。**进程级的干净重启**（工作台「资源管理」里停/起本应用）
    永远比这个可靠 —— 换凭证后优先用那个。
    """
    with _lock:
        client = _runtime["client"]
    if client is None:
        return False, "尚未建立过连接"
    notes = []
    try:
        client._auto_reconnect = False                          # noqa: SLF001
        notes.append("已关闭自动重连")
    except Exception:                                            # noqa: BLE001
        pass
    try:
        import asyncio

        import lark_oapi.ws.client as wsmod
        loop = getattr(wsmod, "loop", None)
        if loop is not None and loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(client._disconnect(), loop)  # noqa: SLF001
            except Exception:                                    # noqa: BLE001
                pass
            loop.call_soon_threadsafe(loop.stop)
            notes.append("已停事件循环")
        else:
            notes.append("事件循环未在跑")
    except Exception as exc:                                     # noqa: BLE001
        notes.append("停循环失败：%s" % exc)
    with _lock:
        _runtime["client"] = None
        _runtime["started"] = False
    return True, "；".join(notes) or "已发出断开指令"


def reload():
    """先断再连（换了凭证不用重启整个应用时用）。

    注意 SDK 的模块级循环被 stop 过之后再 start 属于「复用旧循环」，
    绝大多数情况没问题；一旦发现新凭证没生效，就在工作台「资源管理」里
    把本应用停掉再启动（进程级重启，最干净）。
    """
    ok, note = stop()
    time.sleep(0.6)
    started = start()
    return {
        "ok": bool(started),
        "stopped": ok,
        "stop_note": note,
        "started": started,
        "msg": "已重载长连接" if started else "重载未成功（看 last_error）",
    }


def status():
    cfg = read_config()
    with _lock:
        rt = dict(_runtime)
    connected = _is_connected()
    return {
        "ok": True,
        "app_id_configured": bool(cfg["app_id"]),
        "app_id": cfg["app_id"],
        "secret_configured": bool(cfg["app_secret"]),
        "allow_open_ids": cfg["allow_open_ids"],
        "allow_check": bool(cfg["allow_open_ids"]),
        "started": rt["started"],
        "thread_alive": bool(rt["thread"] and rt["thread"].is_alive()),
        "connected": connected,
        "events": rt["events"],
        "actions": rt["actions"],
        "last_event_at": rt["last_event_at"],
        "last_event": rt["last_event"],
        "last_action": rt["last_action"],
        "last_action_ok": rt["last_action_ok"],
        "last_error": rt["last_error"],
        "config_path": NOTIFY_CFG,
    }
