# -*- coding: utf-8 -*-
"""Ops → 通知中枢桥（P1-2 可观测通知）。

分工沿用现有约定：Ops 只负责「发现什么值得说」，推不推、什么时候推、限流与
免打扰全部交给主进程的通知中枢（``POST /api/notify/event``）。

两类事件：
- ``ops.backup``：每次备份（含调度器每天 10:03 那次）完成后推一条摘要，
  成功 info、失败 error（error 级不受免打扰拦截）；
- ``ops.alert``：后台每 15 分钟自检一次，把**当天新出现**的 warning 合成
  一张卡。同一条 warning 当天只推一次，不会每轮重复。

往主进程投递失败（主进程没启动）只记本地日志、不影响 Ops 本体。
"""
import hashlib
import json
import os
import threading
import time
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
STATE_PATH = os.path.join(ROOT, "data", "ops", "notify_state.json")
EVENT_URL = "http://127.0.0.1:58990/api/notify/event"
SCAN_INTERVAL = 900              # 自检扫描间隔（秒）
FIRST_DELAY = 45                 # 启动后先等一会：避免把「刚开机还没起来」当成告警

# 本机 urllib 会读 HTTP_PROXY，127.0.0.1 走代理会被劫持成 502 —— 必须绕开
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_scan_lock = threading.Lock()
_state_lock = threading.Lock()
_started = {"value": False}


def _today():
    return time.strftime("%Y-%m-%d")


def _h(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]


def emit(payload):
    """投给通知中枢，返回 (ok, msg)；失败不抛。"""
    try:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(EVENT_URL, data=data, method="POST",
                                     headers={"Content-Type": "application/json; charset=utf-8"})
        with _opener.open(req, timeout=6) as resp:
            body = json.loads(resp.read().decode("utf-8") or "{}")
        return bool(body.get("ok")), body.get("msg") or body.get("error") or ""
    except Exception as exc:                                     # noqa: BLE001
        return False, "%s: %s" % (type(exc).__name__, exc)


def _mb(n):
    try:
        return float(n or 0) / 1048576
    except (TypeError, ValueError):
        return 0.0


def notify_backup(manifest):
    """备份完成后的摘要事件。manifest 即 backup.run_backup 的返回。"""
    manifest = manifest or {}
    ok = bool(manifest.get("ok"))
    verified = manifest.get("verified")
    vsum = manifest.get("verify_summary") or {}
    verify_failed = verified is False or bool(vsum.get("failed"))
    dbs = len(manifest.get("dbs") or [])
    errors = manifest.get("errors") or []
    skipped = manifest.get("skipped") or []
    label = manifest.get("label") or "manual"
    size = _mb(manifest.get("total_bytes"))
    if verify_failed:
        head = "备份自动校验失败"
    else:
        head = "备份完成" if ok else "备份失败"
    body = "%s：%d 个库 / %.1f MB" % (head, dbs, size)
    if verified is True:
        body += "；自动校验通过"
    elif verified is False:
        body += "；自动校验未通过"
    if skipped:
        body += "；跳过 %d 个" % len(skipped)
    if errors:
        body += "；错误 %d 个" % len(errors)
    lines = []
    for item in vsum.get("failed") or []:
        lines.append("校验失败：" + str(item)[:110])
    for item in skipped[:4]:
        lines.append("跳过：" + str(item)[:110])
    for item in errors[:4]:
        lines.append("错误：" + str(item)[:110])
    payload = {
        "app": "ops",
        "event": "ops.backup",
        "level": "error" if (not ok or verify_failed) else "info",
        "template": "ops_alert",
        "title": "%s · %s" % (head, label),
        "dedup_key": "ops:backup:%s" % (manifest.get("id") or int(time.time())),
        "data": {"heading": body, "lines": lines, "body": body,
                 "title": "%s · %s" % (head, label),
                 "level": "error" if (not ok or verify_failed) else "info"},
    }
    return emit(payload)


def _load_state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:                                            # noqa: BLE001
        return {}


def _save_state(state):
    try:
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        with open(STATE_PATH, "w", encoding="utf-8", newline="") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception:                                            # noqa: BLE001
        pass


def scan_and_alert(overview_fn):
    """跑一次 overview，把当天新出现的 warning 合成一张卡推出去。"""
    if not _scan_lock.acquire(blocking=False):
        return {"ok": False, "skipped": "busy"}
    try:
        data = overview_fn() or {}
    except Exception as exc:                                     # noqa: BLE001
        return {"ok": False, "error": "overview 失败：%s" % str(exc)[:120]}
    finally:
        _scan_lock.release()
    warnings = data.get("warnings") or []
    if not warnings:
        return {"ok": True, "new": 0}
    today = _today()
    with _state_lock:
        state = _load_state()
        if state.get("date") != today:
            state = {"date": today, "sent": {}}
        sent = state.get("sent") or {}
        new = [w for w in warnings if _h(w) not in sent]
    if not new:
        return {"ok": True, "new": 0}
    payload = {
        "app": "ops",
        "event": "ops.alert",
        "level": "warn",
        "template": "ops_alert",
        "title": "工作台自检：%d 项需要处理" % len(new),
        "dedup_key": "ops:alert:%s:%s" % (today, _h("\n".join(sorted(new))[:600])),
        "data": {"heading": "本次扫描新发现 %d 项问题" % len(new),
                 "lines": new,
                 "body": "；".join(new)[:400],
                 "title": "工作台自检：%d 项需要处理" % len(new),
                 "level": "warn"},
    }
    ok, msg = emit(payload)
    if ok:
        with _state_lock:
            state = _load_state()
            if state.get("date") != today:
                state = {"date": today, "sent": {}}
            sent = dict(state.get("sent") or {})
            for w in new:
                sent[_h(w)] = time.strftime("%Y-%m-%d %H:%M:%S")
            state["sent"] = sent
            _save_state(state)
        # 顺手把磁盘/服务恢复后的旧记录留着当天不重推 —— 次日自然清空
    return {"ok": ok, "new": len(new), "msg": msg}


def _loop(overview_fn):
    time.sleep(FIRST_DELAY)
    while True:
        try:
            scan_and_alert(overview_fn)
        except Exception:                                        # noqa: BLE001
            pass
        time.sleep(SCAN_INTERVAL)


def ensure_worker(overview_fn):
    """启动自检推送线程（幂等）。只应在 Ops 主线程启动时调一次。"""
    with _state_lock:
        if _started["value"]:
            return
        _started["value"] = True
    threading.Thread(target=_loop, args=(overview_fn,), name="ops-notify", daemon=True).start()
