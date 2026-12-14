# -*- coding: utf-8 -*-
"""通知中枢 · 策略与分发

子应用只做一件事：把事件丢进来。**推不推、推几条、什么时候推**全在这里决定。

为什么要单独一层（而不是让每个应用自己判断）：
    限流与免打扰是**全局**的。五个应用各自判断「我现在该不该推」的结果是
    五份独立的计数器 —— 晚上 10 点你会同时收到五条。计数必须集中。

事件契约（``POST /api/notify/event``）::

    {
      "app": "media",                        # 来源应用
      "event": "media.drafted",              # 事件名（对应 config.events 的开关）
      "level": "info",                       # info | warn | error（error 不受免打扰/限流）
      "template": "media_drafted",           # cards.py 里的模板名
      "data": {...},                         # 模板变量
      "dedup_key": "media:drafted:weixin",   # 同键在 dedup_seconds 内只发一次
      "title": "…"                           # 记日志用
    }

投递是**异步**的：``submit()`` 只入队立刻返回，真正的 HTTP 发送在工作线程里做。
这一点很重要 —— media 的发布循环不能因为飞书网络抖动被卡住。
"""
from __future__ import annotations

import collections
import datetime
import json
import os
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request

from . import cards, config, feishu

LOG_PATH = os.path.join(config.BASE_DIR, "data", "setting", "notify_log.jsonl")
LOG_TAIL_MAX = 300          # 内存里的日志条数
LOG_FILE_MAX_LINES = 800    # 落盘超过这个行数就重写（只留尾部）
WORKBENCH = "http://127.0.0.1:58990"

_opener_noproxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_log = collections.deque(maxlen=LOG_TAIL_MAX)
_state = {
    "queue": collections.deque(),          # 待发事件
    "parked": [],                           # 免打扰期间攒下的 (payload)
    "sent_at": collections.deque(),         # 全局发送时间戳（限流用）
    "app_sent_at": {},                      # app -> deque(ts)
    "event_sent_at": {},                    # event -> deque(ts)，事件级频率用
    "dedup": {},                            # dedup_key -> ts
    "last_send": None,                      # 最近一次发送结果
    "last_error": "",
    "started": False,
}
_lock = threading.Lock()
_local_ip = {"value": None}


# ── 工具 ─────────────────────────────────────────────────────────────────────
def _now():
    return datetime.datetime.now()


def _hhmm(dt=None):
    return (dt or _now()).strftime("%H:%M")


def _is_usable_lan(ip):
    """这个地址是不是「手机真能连上」的私网地址。

    ⚠️ 本机开着 Clash 一类代理时，默认路由会被 fake-IP 段接管，
    ``connect(("223.5.5.5", 80))`` 拿到的会是 ``198.18.x.x``（benchmark 段，
    Clash fake-IP 的默认池）—— 那个地址手机连不上，放进卡片按钮等于给个死链。
    所以这里只认 RFC1918 私网，并显式排除 198.18.0.0/15 与链路本地段。
    """
    try:
        parts = [int(x) for x in ip.split(".")]
    except ValueError:
        return False
    if len(parts) != 4:
        return False
    a, b = parts[0], parts[1]
    if a == 127 or a == 0:
        return False
    if a == 169 and b == 254:            # 链路本地
        return False
    if a == 198 and b in (18, 19):       # Clash fake-IP 池
        return False
    return (a == 10
            or (a == 172 and 16 <= b <= 31)
            or (a == 192 and b == 168))


def lan_ip():
    """探本机局域网 IP。探不到可用地址时返回空串（调用方据此**不放**按钮）。

    两条路都试：先问系统主机名（最准，能拿到真实网卡地址），
    再退回 UDP connect 拿出口地址（会被代理伪造，所以要过 ``_is_usable_lan``）。
    """
    if _local_ip["value"] is not None:
        return _local_ip["value"]
    candidates = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            candidates.append(info[4][0])
    except Exception:                                           # noqa: BLE001
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("223.5.5.5", 80))
            candidates.append(s.getsockname()[0])
        finally:
            s.close()
    except Exception:                                           # noqa: BLE001
        pass
    good = [ip for ip in candidates if _is_usable_lan(ip)]
    # 192.168.x 最常见（家用路由器），优先；其次 10.x；最后 172.16-31.x
    def rank(ip):
        a, b = ip.split(".")[0], ip.split(".")[1]
        return {"192": 0, "10": 1}.get(a, 2)
    good.sort(key=rank)
    _local_ip["value"] = good[0] if good else ""
    return _local_ip["value"]


def mobile_url(cfg=None):
    """卡片上「打开工作台」按钮的目标地址。

    探不到可用的局域网地址时返回空串 —— cards.py 见到空串就不放按钮。
    宁可少一个按钮，也不要放一个手机打不开的死链。
    """
    cfg = cfg or config.load()
    explicit = (cfg.get("mobile_url") or "").strip()
    if explicit:
        return explicit
    ip = lan_ip()
    return ("http://%s:58990/m" % ip) if ip else ""


def _parse_hhmm(text, fallback):
    try:
        parts = str(text).split(":")
        return int(parts[0]) % 24, int(parts[1]) % 60
    except Exception:                                            # noqa: BLE001
        return fallback


def _in_quiet(cfg, dt=None):
    qh = cfg.get("quiet_hours") or {}
    if not qh.get("enabled"):
        return False
    dt = dt or _now()
    now = dt.hour * 60 + dt.minute
    sh, sm = _parse_hhmm(qh.get("start"), (23, 0))
    eh, em = _parse_hhmm(qh.get("end"), (7, 30))
    start, end = sh * 60 + sm, eh * 60 + em
    if start == end:
        return False
    if start < end:                       # 当天内，如 01:00-06:00
        return start <= now < end
    return now >= start or now < end      # 跨零点，如 23:00-07:30


def _digest_due(cfg, dt=None):
    """免打扰攒批到了该发的点没有。"""
    qh = cfg.get("quiet_hours") or {}
    if not qh.get("enabled") or not _state["parked"]:
        return False
    dt = dt or _now()
    hh, mm = _parse_hhmm(qh.get("digest_at"), (8, 0))
    if dt.hour * 60 + dt.minute < hh * 60 + mm:
        return False
    return not _in_quiet(cfg, dt)


def _record(item):
    item = dict(item)
    item.setdefault("at", _now().isoformat(timespec="seconds"))
    _log.append(item)
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        lines = None
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 512 * 1024:
            with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()[-LOG_FILE_MAX_LINES:]
        mode = "w" if lines is not None else "a"
        with open(LOG_PATH, mode, encoding="utf-8", newline="") as fh:
            if lines:
                fh.writelines(lines)
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    except Exception:                                            # noqa: BLE001
        pass          # 日志写不进去不值得影响通知


# ── 策略 ─────────────────────────────────────────────────────────────────────
def _allow(cfg, app, event, level, dedup_key):
    """返回 (allow, reason)。reason 非空表示被挡下的原因。"""
    if not cfg.get("enabled", True):
        return False, "disabled"
    policy = config.event_policy(event)
    if not policy.get("enabled", True):
        return False, "event_off"
    level = (level or policy.get("level") or "info").lower()
    hard = level == "error"                 # 错误级别插队：免打扰与限流都不拦
    now = time.time()
    lim = cfg.get("rate_limit") or {}

    if dedup_key:
        window = float(lim.get("dedup_seconds") or 600)
        last = _state["dedup"].get(dedup_key)
        if last and now - last < window:
            return False, "dedup(%ds 内重复)" % int(window)

    # 事件级频率：每条事件可以单独设「每小时最多 N 条」与「两次之间至少隔 N 分钟」。
    # 位置在 dedup 之后、hard 判断之前 —— 所以**连 error 级也受它约束**。
    # 为什么必须管住 error：小红书登录二维码每轮都换一个去重键，dedup 拦不住，
    # 而 error 级又跳过全局限流，不给它自己一道闸就会 5 分钟刷一条。
    ev_per_hour = int(policy.get("per_hour") or 0)
    ev_gap_min = int(policy.get("min_interval_minutes") or 0)
    if ev_per_hour > 0 or ev_gap_min > 0:
        bucket = _state["event_sent_at"].setdefault(event, collections.deque())
        cutoff = now - 3600
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if ev_per_hour > 0 and len(bucket) >= ev_per_hour:
            return False, "rate_limit(%s %d/小时已满)" % (event, ev_per_hour)
        if ev_gap_min > 0 and bucket and now - bucket[-1] < ev_gap_min * 60:
            return False, "event_interval(%s 距上次 %d 分钟，最小间隔 %d 分钟)" % (
                event, int((now - bucket[-1]) // 60), ev_gap_min)

    if not hard:
        if _in_quiet(cfg):
            return False, "quiet_hours"
        per_hour = int(lim.get("per_hour") or 0)
        if per_hour > 0:
            cutoff = now - 3600
            while _state["sent_at"] and _state["sent_at"][0] < cutoff:
                _state["sent_at"].popleft()
            if len(_state["sent_at"]) >= per_hour:
                return False, "rate_limit(全局 %d/小时已满)" % per_hour
        per_app = int(lim.get("per_app_per_hour") or 0)
        if per_app > 0 and app:
            bucket = _state["app_sent_at"].setdefault(app, collections.deque())
            cutoff = now - 3600
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= per_app:
                return False, "rate_limit(%s %d/小时已满)" % (app, per_app)
    return True, ""


def _mark_sent(app, dedup_key, event=""):
    now = time.time()
    _state["sent_at"].append(now)
    if app:
        _state["app_sent_at"].setdefault(app, collections.deque()).append(now)
    if event:
        _state["event_sent_at"].setdefault(event, collections.deque()).append(now)
        # 顺手清理老事件桶，避免长跑之后 dict 无限增长
        if len(_state["event_sent_at"]) > 200:
            cutoff = now - 86400
            for key in [k for k, v in _state["event_sent_at"].items()
                        if not v or v[-1] < cutoff]:
                _state["event_sent_at"].pop(key, None)
    if dedup_key:
        _state["dedup"][dedup_key] = now
        # 顺手清理老键，避免长跑之后 dict 无限增长
        if len(_state["dedup"]) > 500:
            cutoff = now - 86400
            for key in [k for k, v in _state["dedup"].items() if v < cutoff]:
                _state["dedup"].pop(key, None)


# ── 发送 ─────────────────────────────────────────────────────────────────────
def _deliver_image(cfg, path):
    """发一张本地图片（先上传拿 image_key，再发 image 消息）。返回 (ok, detail)。"""
    channel = (cfg.get("channel") or "local").strip()
    if channel not in ("feishu_app", "feishu_webhook"):
        return False, "当前渠道不支持图片（%s）" % channel
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except Exception as exc:                                     # noqa: BLE001
        return False, "读图片失败：%s: %s" % (type(exc).__name__, exc)
    if not raw:
        return False, "图片是空的"
    key, err = feishu.upload_image(cfg, raw)
    if err:
        return False, "上传图片失败：%s" % err
    return feishu.send_image(cfg, key)


def _deliver(cfg, payload):
    """真正发出去。返回 (ok, detail)。

    ``payload["image_path"]``（可选）：卡片刻**另发一条图片消息**，而不是塞进卡片。
    飞书卡片里嵌图要 image_key 且手机端体验差；群里单独发一条能点开看大图，
    也符合「换内容另发新消息、不动原卡片」的既有习惯（见 方案文档）。
    """
    channel = (cfg.get("channel") or "local").strip()
    tmpl = payload.get("template") or "generic"
    data = dict(payload.get("data") or {})
    data.setdefault("mobile_url", mobile_url(cfg))
    data.setdefault("app", payload.get("app"))
    data.setdefault("title", payload.get("title"))
    data.setdefault("level", payload.get("level"))
    card = cards.build(tmpl, data)
    if channel == "local":
        return _deliver_local(payload, data)
    ok, detail = feishu.send_card(cfg, card)
    image_path = (payload.get("image_path") or "").strip()
    if image_path:
        # 卡片失败还发图没意义；卡片成功但发图失败也不算整条失败（正文已经送达）
        if not ok:
            detail = "%s；图片未发（卡片失败）" % detail
        else:
            img_ok, img_detail = _deliver_image(cfg, image_path)
            detail = "%s；%s%s" % (detail, "附图：" if img_ok else "附图失败：", img_detail)
    return ok, detail


# Windows 自带 PowerShell 的 AppUserModelID —— 用它发 Toast，系统才认这个来源
# （随手编一个 AUMID 会「调用成功但桌面上什么都不弹」，很难排查）。
_PS_AUMID = (r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}"
             r"\WindowsPowerShell\v1.0\powershell.exe")


def _toast_via_powershell(title, body):
    """零依赖桌面通知：调系统自带 PowerShell 的 WinRT Toast。

    为什么要这条兜底：``winotify`` 是**三方包**，而主进程跑在系统 Python 上
    （仓库约定：主进程不引入三方依赖），本机也装不上（离线）。
    PowerShell 是 Windows 自带的，WinRT Toast 也是 —— 一条命令的事，不用装任何东西。
    中文经**环境变量**传入，绕开命令行引号与代码页两重坑。
    """
    ps = (
        "$ErrorActionPreference='Stop';"
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications,"
        " ContentType=WindowsRuntime] | Out-Null;"
        "$t=[Windows.UI.Notifications.ToastTemplateType]::ToastText02;"
        "$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent($t);"
        "$n=$x.GetElementsByTagName('text');"
        "$n.Item(0).AppendChild($x.CreateTextNode($env:WB_TT)) | Out-Null;"
        "$n.Item(1).AppendChild($x.CreateTextNode($env:WB_TB)) | Out-Null;"
        "$toast=[Windows.UI.Notifications.ToastNotification]::new($x);"
        "$aumid=$env:WB_TA;"
        "if([string]::IsNullOrWhiteSpace($aumid))"
        "{ [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier().Show($toast) }"
        "else"
        "{ [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($aumid).Show($toast) };"
    )
    env = dict(os.environ)
    env.update({"WB_TT": str(title)[:80], "WB_TB": str(body)[:180], "WB_TA": _PS_AUMID})
    env.pop("HTTP_PROXY", None)
    env.pop("HTTPS_PROXY", None)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
        env=env, capture_output=True, timeout=15, creationflags=flags)
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", "replace").strip()
        raise RuntimeError(err.splitlines()[-1][:200] if err else "powershell 非零退出")


def _deliver_local(payload, data):
    """桌面兜底：winotify → PowerShell Toast → 只记日志。

    主进程是 pythonw 静默启动的，用 print 弹不出任何东西 —— 所以这里
    宁可静默也不抛异常（通知是辅助通道）。
    """
    title = payload.get("title") or "工作台通知"
    body = (data.get("body") or data.get("summary")
            or "（详情请打开工作台查看）")
    try:
        from winotify import Notifier                        # type: ignore
        Notifier(app_id="工作台", title=title, msg=str(body)[:180]).show()
        return True, "已弹桌面通知（winotify）"
    except Exception:                                        # noqa: BLE001
        pass
    try:
        _toast_via_powershell(title, body)
        return True, "已弹桌面通知（PowerShell Toast）"
    except Exception as exc:                                 # noqa: BLE001
        return False, "无可用桌面通知后端（%s）" % type(exc).__name__


def _handle(payload):
    cfg = config.load()
    app = payload.get("app") or ""
    event = payload.get("event") or "generic"
    level = (payload.get("level") or "").lower()
    dedup_key = payload.get("dedup_key") or ""
    allow, reason = _allow(cfg, app, event, level, dedup_key)
    if not allow:
        if reason == "quiet_hours":
            with _lock:
                _state["parked"].append(payload)
            _record({"app": app, "event": event, "title": payload.get("title"),
                     "dropped": reason, "level": level})
        else:
            _record({"app": app, "event": event, "title": payload.get("title"),
                     "dropped": reason, "level": level})
        return
    ok, detail = _deliver(cfg, payload)
    if ok:
        _mark_sent(app, dedup_key, event)
    with _lock:
        _state["last_send"] = {"at": _now().isoformat(timespec="seconds"),
                               "ok": ok, "detail": detail,
                               "event": event, "app": app,
                               "channel": cfg.get("channel")}
        if not ok:
            _state["last_error"] = detail
    _record({"app": app, "event": event, "level": level,
             "title": payload.get("title"), "ok": ok, "detail": detail,
             "channel": cfg.get("channel")})


def _handle_force(payload):
    """绕过策略层直接发 —— **只给手动测试按钮用**。

    为什么要绕：测试的价值就在于「点一下立刻看到卡片」，而免打扰（23:00-07:30）
    恰恰是用户最可能来调通知的时间段；被攒到明早 8 点的测试卡等于没测。
    业务事件绝不许带 force（它们该被免打扰/限流/去重管着），这条路径
    不入队、不计入限流计数，只记流水方便排障。
    """
    app = payload.get("app") or ""
    event = payload.get("event") or "generic"
    try:
        cfg = config.load()
        ok, detail = _deliver(cfg, payload)
        channel = cfg.get("channel")
    except Exception as exc:                                     # noqa: BLE001
        ok, detail, channel = False, "%s: %s" % (type(exc).__name__, exc), ""
    with _lock:
        _state["last_send"] = {"at": _now().isoformat(timespec="seconds"),
                               "ok": ok, "detail": detail,
                               "event": event, "app": app, "channel": channel}
        if not ok:
            _state["last_error"] = detail
    _record({"app": app, "event": event,
             "level": (payload.get("level") or "").lower(),
             "title": payload.get("title"), "ok": ok, "detail": detail,
             "channel": channel, "force": True})


def _flush_parked(cfg):
    with _lock:
        parked = list(_state["parked"])
        _state["parked"] = []
    if not parked:
        return
    lines = []
    for item in parked:
        title = item.get("title") or item.get("event") or "通知"
        lines.append(title)
    data = {"count": len(parked), "lines": lines, "mobile_url": mobile_url(cfg)}
    card = cards.build("quiet_digest", data)
    ok, detail = feishu.send_card(cfg, card) if (cfg.get("channel") or "local") != "local" \
        else _deliver_local({"title": "夜间汇总"}, data)
    if ok:
        _mark_sent("", "")
    _record({"app": "notify", "event": "quiet_digest", "level": "info",
             "title": "夜间汇总 %d 条" % len(parked), "ok": ok, "detail": detail,
             "channel": cfg.get("channel")})


def _worker():
    while True:
        try:
            cfg = config.load()
            if _digest_due(cfg):
                _flush_parked(cfg)
            payload = None
            with _lock:
                if _state["queue"]:
                    payload = _state["queue"].popleft()
            if payload is None:
                time.sleep(1.0)
                continue
            _handle(payload)
        except Exception as exc:                                  # noqa: BLE001
            with _lock:
                _state["last_error"] = "%s: %s" % (type(exc).__name__, exc)
            _record({"app": "notify", "event": "worker_error", "ok": False,
                     "detail": str(exc)})
            time.sleep(1.0)


def ensure_worker():
    """启动工作线程（幂等）。蓝图注册时调一次。"""
    with _lock:
        if _state["started"]:
            return
        _state["started"] = True
    threading.Thread(target=_worker, name="notify-worker", daemon=True).start()


# ── 对外 ─────────────────────────────────────────────────────────────────────
def submit(payload):
    """投递一个事件（立即返回，不等发送）。

    force=True 的载荷不入队、不走免打扰/限流/去重，直接后台发送 ——
    只有手动测试按钮这么干（见 ``_handle_force``）。
    """
    ensure_worker()
    payload = dict(payload or {})
    if not payload.get("event"):
        return False, "缺少 event"
    if payload.get("force"):
        threading.Thread(target=_handle_force, args=(payload,), daemon=True).start()
        return True, "已直接发送（force，绕过免打扰与限流）"
    with _lock:
        _state["queue"].append(payload)
        size = len(_state["queue"])
    return True, "已入队（队列 %d）" % size


def send_now(payload):
    """同步发送（测试按钮用），方便把失败原因直接回给界面。"""
    ensure_worker()
    cfg = config.load()
    ok, detail = _deliver(cfg, dict(payload or {}))
    _record({"app": (payload or {}).get("app") or "notify",
             "event": (payload or {}).get("event") or "test",
             "title": (payload or {}).get("title"), "ok": ok, "detail": detail,
             "channel": cfg.get("channel"), "sync": True})
    return ok, detail


# ── 动作（飞书按钮回调）──────────────────────────────────────────────────────
MEDIA = "http://127.0.0.1:58005"
TODO = "http://127.0.0.1:58004"


def _media_post(api_path, payload, timeout=25):
    data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request("%s%s" % (MEDIA, api_path), data=data, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    try:
        with _opener_noproxy.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        try:
            return True, json.loads(body)
        except ValueError:
            return True, {"raw": body[:200]}
    except urllib.error.HTTPError as exc:
        try:
            return False, json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:                                        # noqa: BLE001
            return False, {"detail": "HTTP %s" % exc.code}
    except Exception as exc:                                     # noqa: BLE001
        return False, {"detail": "发帖中心未运行？(%s)" % type(exc).__name__}


# 动作白名单：只有这里列出的动作会被执行。
# 刻意**不做**通用 URL 转发 —— 否则这个接口就成了一个本机开放代理。
def _media_get(api_path, timeout=15):
    """读发帖中心（只 GET 固定前缀，不接受外部传入的 URL）。"""
    req = urllib.request.Request("%s%s" % (MEDIA, api_path), method="GET")
    try:
        with _opener_noproxy.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        try:
            return True, json.loads(body)
        except ValueError:
            return True, {"raw": body[:200]}
    except urllib.error.HTTPError as exc:
        try:
            return False, json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:                                        # noqa: BLE001
            return False, {"detail": "HTTP %s" % exc.code}
    except Exception as exc:                                     # noqa: BLE001
        return False, {"detail": "发帖中心未运行？(%s)" % type(exc).__name__}


def _act_media_read(value):
    """把一篇稿子的正文作为**新消息**发回飞书（不换当前那张审批卡）。

    为什么不就地换卡：审批卡上挂着「立即发布 / 换一篇 / 全部丢弃」，
    换掉卡 = 把按钮弄没了，用户读完正文就回不去拍板了。所以正文另起一条。
    也正因为要「不动原卡」，这里返回**三元组**，第三项 None = 调用方别碰卡片。

    为什么不给个网页链接：那条路要求手机和电脑在同一局域网。实测手机在另一个
    WiFi，点开就是「无法加载网页」。走飞书自己的消息通道则跟网络无关。
    """
    try:
        aid = int(value.get("article_id"))
    except (TypeError, ValueError):
        return False, "缺少文章 id"
    ok, art = _media_get("/api/articles/%d" % aid)
    if not ok or not isinstance(art, dict) or not (art.get("title") or art.get("content")):
        bad = art if isinstance(art, dict) else {}
        return False, "读不到这篇稿子：%s" % (bad.get("error") or bad.get("detail") or "无内容")
    if not art.get("platform_label") and value.get("platform_label"):
        art["platform_label"] = value["platform_label"]
    sent, detail = feishu.send_card(config.load(), cards.build("article", art))
    if not sent:
        return False, "正文没发出去：%s" % detail
    return True, "正文已单独发一条消息，看完回上面那张卡片点按钮", None


def _act_notify_ping(value):
    """按钮链路自检：什么都不做，只回一个时间戳。

    存在的意义是让「验证按钮能不能回传」这件事**没有副作用** ——
    业务卡的按钮要么会发布内容、要么会删稿，第一次联调不该拿它们冒险。
    """
    return True, "链路 OK，工作台于 %s 收到这次点击" % _now().strftime("%H:%M:%S")


def _act_media_approve(value):
    platform = (value.get("platform") or "").strip()
    ok, resp = _media_post("/api/daily-pipeline/publish-now", {"platform": platform})
    if not ok or not resp.get("ok"):
        return False, "提交失败：%s" % (resp.get("error") or resp.get("detail") or "未知")
    return True, "已提交立即发布（%s）" % (value.get("platform_label") or platform)


def _act_media_regenerate(value):
    platform = (value.get("platform") or "").strip()
    ok, resp = _media_post("/api/daily-pipeline/draft-now",
                           {"platform": platform, "force": 1, "replace": 1})
    if not ok or not resp.get("ok"):
        return False, "换稿失败：%s" % (resp.get("error") or resp.get("detail") or "未知")
    return True, "已在后台换稿，成稿后会再推一张卡片"


def _act_media_discard(value):
    payload = {}
    if value.get("queue_id"):
        payload["queue_id"] = value["queue_id"]
    else:
        payload["platform"] = (value.get("platform") or "").strip()
    ok, resp = _media_post("/api/daily-pipeline/discard-drafted", payload)
    if not ok or not resp.get("ok"):
        return False, "丢弃失败：%s" % (resp.get("error") or resp.get("detail") or "未知")
    return True, "已丢弃 %s 篇待发稿" % (resp.get("discarded", ""))


def _act_hotlist_mute(value):
    source = (value.get("source") or "").strip()
    if not source:
        return False, "缺少 source"
    cfg = config.load()
    muted = dict(cfg.get("hotlist", {}).get("muted") or {})
    muted[source] = _now().strftime("%Y-%m-%d")
    config.save({"hotlist": {"muted": muted}})
    return True, "今天不再推 %s 的热点" % source


def _todo_get(api_path, timeout=10):
    """读待办服务（同样只 GET 固定前缀）。"""
    req = urllib.request.Request("%s%s" % (TODO, api_path), method="GET")
    try:
        with _opener_noproxy.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        try:
            return True, json.loads(body)
        except ValueError:
            return True, {"raw": body[:200]}
    except urllib.error.HTTPError as exc:
        try:
            return False, json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:                                        # noqa: BLE001
            return False, {"detail": "HTTP %s" % exc.code}
    except Exception as exc:                                     # noqa: BLE001
        return False, {"detail": "待办服务未运行？(%s)" % type(exc).__name__}


def _todo_post(api_path, payload=None, timeout=15):
    data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request("%s%s" % (TODO, api_path), data=data, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    try:
        with _opener_noproxy.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        try:
            return True, json.loads(body)
        except ValueError:
            return True, {"raw": body[:200]}
    except urllib.error.HTTPError as exc:
        try:
            return False, json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:                                        # noqa: BLE001
            return False, {"detail": "HTTP %s" % exc.code}
    except Exception as exc:                                     # noqa: BLE001
        return False, {"detail": "待办服务未运行？(%s)" % type(exc).__name__}


def _todo_card_data(boot, full=False):
    """把待办 ``/bootstrap`` 的返回归成 ``cards.todo_items`` 的数据。

    分组顺序就是"该先看哪个"：逾期 → 今日到期 → 高优未完 → 其他。
    ``full=True``（点「看全部待办」发回来的那条）时不截断「其他」。
    """
    today = _now().strftime("%Y-%m-%d")
    all_tasks = boot.get("tasks") or []
    undone = [t for t in all_tasks if not t.get("done")]
    overdue, today_due, high, rest = [], [], [], []
    for task in undone:
        due = (task.get("due") or "").strip()
        row = {"id": task.get("id"), "title": task.get("title") or "", "due": due}
        if task.get("overdue") or (due and due < today):
            overdue.append(row)
        elif due == today:
            today_due.append(row)
        elif (task.get("priority") or "") == "high":
            high.append(row)
        else:
            rest.append(row)
    groups = []
    if overdue:
        groups.append({"label": "逾期", "mark": "🔴", "items": overdue})
    if today_due:
        groups.append({"label": "今日到期", "mark": "🟠", "items": today_due})
    if high:
        groups.append({"label": "高优未完", "mark": "🔵", "items": high})
    if rest and (full or not groups):
        groups.append({"label": "其他未完" if full else "待办", "mark": "·",
                       "items": rest})
    return {"date": today, "groups": groups, "full": bool(full),
            "done": sum(1 for t in all_tasks if t.get("done")),
            "total": len(all_tasks)}


def _act_todo_refresh(value):
    """就地重取一次待办并换卡。新卡片已不再挂「刷新」，这里留着是因为**已经发到
    飞书里的旧卡片**上还有那个按钮 —— 点它不能变成「按钮没有接上」。"""
    ok, boot = _todo_get("/bootstrap")
    if not ok or not isinstance(boot, dict):
        bad = boot if isinstance(boot, dict) else {}
        return False, "读不到待办：%s" % (bad.get("detail") or "无返回")
    data = _todo_card_data(boot)
    return True, "已刷新（%s）" % data["date"], cards.build("todo_items", data)


def _act_todo_done(value):
    """清单行上的「完成」：真把这条勾掉，再就地换一张同视图的清单卡。

    返回三元组、第三项是卡片 —— 点完这一行当场从卡上消失、顶部进度 +1，
    比只弹一句 toast 直观。``value["full"]`` 表示勾完还得回到「全部」这个视图。
    这是清单行按钮的正主：``刷新`` 只是占位，勾选才是真动作。
    """
    try:
        tid = int(value.get("id") or 0)
    except (TypeError, ValueError):
        tid = 0
    if not tid:
        return False, "按钮里没带任务号"
    ok, resp = _todo_post("/tasks/%d/toggle" % tid)
    if not ok or not (isinstance(resp, dict) and resp.get("ok", True)):
        bad = resp if isinstance(resp, dict) else {}
        return False, "勾不动这条：%s" % (bad.get("msg") or bad.get("detail") or "未知")
    ok2, boot = _todo_get("/bootstrap")
    if not ok2 or not isinstance(boot, dict):
        return True, "已勾掉这条（清单没刷新出来）", None
    data = _todo_card_data(boot, full=bool(value.get("full")))
    return True, "已勾掉这条", cards.build("todo_items", data)


def _act_todo_list(value):
    """「看全部待办」—— 另发一条完整清单，**不动当前这张卡**（同 media.read）。"""
    ok, boot = _todo_get("/bootstrap")
    if not ok or not isinstance(boot, dict):
        bad = boot if isinstance(boot, dict) else {}
        return False, "读不到待办：%s" % (bad.get("detail") or "无返回")
    data = _todo_card_data(boot, full=True)
    sent, detail = feishu.send_card(config.load(), cards.build("todo_items", data))
    if not sent:
        return False, "清单没发出去：%s" % detail
    return True, "已把全部待办单独发一条", None


def _act_todo_task_done(value):
    """单条 🔔 提醒卡上的「标记完成」。

    走 todo 的 ``/tasks/<id>/complete``（幂等，只往「完成」这一个方向走），
    **不用 toggle** —— 卡片回调是无状态的：这条要是已经被别的途径勾掉了，
    再 toggle 一次反而把它取消完成，那是真错。

    完成后把这张卡换成回执卡（绿），而不是留着「标记完成」按钮让人再点一次。
    """
    try:
        tid = int(value.get("id") or 0)
    except (TypeError, ValueError):
        tid = 0
    if not tid:
        return False, "按钮里没带任务号"
    ok, resp = _todo_post("/tasks/%d/complete" % tid)
    if not ok or not (isinstance(resp, dict) and resp.get("ok", True)):
        bad = resp if isinstance(resp, dict) else {}
        return False, "标记失败：%s" % (bad.get("msg") or bad.get("detail") or "未知")
    title = resp.get("title") or ""
    nxt = resp.get("next") or None
    msg = "已完成" + ("，下次 %s" % str(nxt.get("due") or "")[5:] if nxt else "")
    return True, msg, cards.build("todo_task_done",
                                  {"title": title, "mobile_url": mobile_url()})


ACTIONS = {
    "notify.ping": _act_notify_ping,
    "todo.done": _act_todo_done,
    "todo.list": _act_todo_list,
    "todo.refresh": _act_todo_refresh,
    "todo.task_done": _act_todo_task_done,
    "media.read": _act_media_read,
    "media.approve": _act_media_approve,
    "media.regenerate": _act_media_regenerate,
    "media.discard": _act_media_discard,
    "hotlist.mute": _act_hotlist_mute,
}

_BUILD_GENERIC = object()      # 哨兵：动作没给卡片 → 兜底造一张「已执行」卡


def handle_action(value, operator=None):
    """处理一次卡片按钮点击。返回 (ok, msg, card)。

    **无论成功、失败还是被拒，都记一条流水** —— 尤其是「按钮没接上」这种，
    用户视角就是「我点了没反应」，只有日志能告诉他是动作名对不上还是没放行。
    """
    value = value or {}
    who = ""
    if isinstance(operator, dict):
        who = operator.get("name") or operator.get("open_id") or ""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            _record({"app": "notify", "event": "action", "title": "(非法)",
                     "ok": False, "detail": "按钮回传数据不是 JSON",
                     "operator": who, "rejected": True})
            return False, "按钮回传数据不是 JSON", None
    action = (value.get("action") or "").strip()
    fn = ACTIONS.get(action)
    if fn is None:
        _record({"app": "notify", "event": "action", "title": action or "(空)",
                 "ok": False, "detail": "这个按钮还没有接上", "operator": who,
                 "rejected": True})
        return False, "这个按钮还没有接上（%s）" % (action or "空"), None
    try:
        res = fn(value)
    except Exception as exc:                                     # noqa: BLE001
        res = (False, "%s: %s" % (type(exc).__name__, exc))
    if not isinstance(res, tuple) or len(res) < 2:
        res = (False, "动作返回格式不对")
    ok, msg = res[0], res[1]
    # 动作可以返回三元组：第三项就是「这张卡要不要换」。
    # 给 None = 这个动作自己另发了一条消息（如 media.read 发正文），别动当前卡片。
    card_override = res[2] if len(res) == 3 else _BUILD_GENERIC
    _record({"app": "notify", "event": "action", "title": action,
             "ok": ok, "detail": msg, "operator": who})
    card = None
    if ok and card_override is not None:
        card = card_override if card_override is not _BUILD_GENERIC else cards.build("generic", {
            "title": "已执行：%s" % action,
            "body": msg,
            "app": value.get("app") or "",
            "mobile_url": mobile_url(),
        })
    return ok, msg, card


# ── 状态与日志 ───────────────────────────────────────────────────────────────
def status():
    cfg = config.load()
    ready, why = config.channel_ready(cfg)
    with _lock:
        size = len(_state["queue"])
        parked = len(_state["parked"])
        last = dict(_state["last_send"]) if _state["last_send"] else None
        err = _state["last_error"]
        sent_1h = len(_state["sent_at"])
    return {
        "ok": True,
        "enabled": bool(cfg.get("enabled", True)),
        "channel": cfg.get("channel"),
        "channel_ready": ready,
        "channel_note": why,
        "in_quiet_hours": _in_quiet(cfg),
        "queue": size,
        "parked": parked,
        "sent_last_hour": sent_1h,
        "last_send": last,
        "last_error": err,
        "mobile_url": mobile_url(cfg),
        "lan_ip": lan_ip(),
        "feishu_app_configured": bool((cfg.get("feishu") or {}).get("app_id")),
    }


def log_tail(n=100):
    with _lock:
        items = list(_log)[-max(1, int(n)):]
    items.reverse()
    return items
