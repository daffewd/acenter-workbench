# -*- coding: utf-8 -*-
"""调度 / 事件 / 审批 / 审计的执行引擎。"""
import json
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import store
from cron import Cron

JOB_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix="job")
EVENT_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="event")
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_tick_lock = threading.Lock()
RISKS = ("L0", "L1", "L2", "L3", "L4", "L5")


def _now():
    return store.now()


def _iso(dt=None):
    return store.iso(dt)


def _json(text, default):
    try:
        obj = json.loads(text or "")
        return obj if isinstance(obj, (dict, list)) else default
    except Exception:                                          # noqa: BLE001
        return default


def _call(url, method="POST", payload=None, timeout=15, headers=None):
    body = None
    hdrs = {"Content-Type": "application/json"}
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=body, method=method or "POST", headers=hdrs)
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:2000]


# ──────────────────────────────────────────────────────────────────────────
# 任务
# ──────────────────────────────────────────────────────────────────────────
def compute_next(job, base=None):
    base = base or _now()
    typ = job.get("type")
    try:
        if typ == "cron":
            nxt = Cron(job.get("schedule")).next_after(base)
            return _iso(nxt) if nxt else None
        if typ == "interval":
            sec = max(30, int(job.get("schedule") or 300))
            return _iso(base + timedelta(seconds=sec))
    except Exception:                                          # noqa: BLE001
        return None
    return None


def refresh_next(job_id):
    job = store.one("SELECT * FROM jobs WHERE id=?", (job_id,))
    if job:
        nxt = compute_next(job)
        store.execute("UPDATE jobs SET next_run_at=?, updated_at=? WHERE id=?",
                      (nxt, _iso(), job_id))
        return nxt
    return None


def _slots_since(job, now_dt):
    """迟到多久算「错过」。间隔任务按 2 个周期，cron 任务按 30 分钟。"""
    if job.get("type") == "interval":
        return max(300, int(job.get("schedule") or 300) * 2)
    return 1800


def run_job(job_id, trigger="manual"):
    """执行一次任务（同步，含重试）。返回 run dict。"""
    job = store.one("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not job:
        return {"ok": False, "error": "job_not_found"}
    started = _iso()
    run_id = store.execute(
        """INSERT INTO runs(job_id,trigger,status,slot,attempt,started_at)
           VALUES(?,?,?,?,?,?)""",
        (job_id, trigger, "running", job.get("next_run_at") or "", 1, started))
    payload = _json(job.get("payload"), {})
    target = job.get("target_url") or ""
    url_ok = bool(target)
    status, resp, err, attempts = 0, "", "", 0
    if not url_ok:
        err = "任务未配置 target_url"
    else:
        for attempt in range(1, 4):
            attempts = attempt
            try:
                status, resp = _call(target, job.get("method") or "POST", payload,
                                     timeout=15,
                                     headers={"X-Scheduler-Job": str(job_id),
                                              "X-Scheduler-Trigger": trigger})
                if 200 <= status < 300:
                    err = ""
                    break
                err = "HTTP %s: %s" % (status, resp[:300])
            except Exception as exc:                            # noqa: BLE001
                status, err = 0, "%s: %s" % (type(exc).__name__, exc)
            if attempt < 3:
                time.sleep(2 ** attempt)
    ok = bool(url_ok) and not err
    final = "ok" if ok else "dead"
    store.execute(
        """UPDATE runs SET status=?,attempt=?,finished_at=?,http_status=?,
                          response=?,error=? WHERE id=?""",
        (final, attempts, _iso(), status, resp[:4000], err[:2000], run_id))
    store.execute(
        "UPDATE jobs SET last_run_at=?,last_status=?,last_error=?,updated_at=? WHERE id=?",
        (_iso(), final, err[:500], _iso(), job_id))
    if not ok:
        store.execute(
            """INSERT INTO dead_letter(job_id,run_id,reason,payload,created_at)
               VALUES(?,?,?,?,?)""",
            (job_id, run_id, err[:500], json.dumps(payload, ensure_ascii=False),
             _iso()))
    return {"ok": ok, "run_id": run_id, "status": final, "http_status": status,
            "error": err, "attempts": attempts, "target": target}


def tick():
    """后台 10s 心跳：补 next_run、处理到期任务、清理过期审批。"""
    if not _tick_lock.acquire(blocking=False):
        return
    try:
        expire_approvals()
        now_dt = _now()
        now_iso = _iso(now_dt)
        jobs = store.rows(
            "SELECT * FROM jobs WHERE enabled=1 AND type IN ('cron','interval')")
        for job in jobs:
            nxt = job.get("next_run_at")
            if not nxt:
                refresh_next(job["id"])
                continue
            try:
                due_dt = datetime.fromisoformat(nxt)
            except ValueError:
                refresh_next(job["id"])
                continue
            if due_dt.tzinfo is None:
                due_dt = due_dt.replace(tzinfo=store.TZ)
            if due_dt > now_dt:
                continue
            late = (now_dt - due_dt).total_seconds()
            missed = late > _slots_since(job, now_dt)
            # 先推进下一次，避免并发/重启重复触发
            store.execute("UPDATE jobs SET next_run_at=?, updated_at=? WHERE id=?",
                          (compute_next(job, now_dt), now_iso, job["id"]))
            if missed:
                store.execute(
                    """INSERT INTO runs(job_id,trigger,status,slot,attempt,started_at,
                                        finished_at,response)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (job["id"], "missed", "missed", nxt, 0, now_iso, now_iso,
                     "关机/停服期间错过，只补发一次，不重放全部步骤"))
            trigger = "catchup" if missed else ("cron" if job["type"] == "cron" else "interval")
            JOB_POOL.submit(run_job, job["id"], trigger)
    finally:
        _tick_lock.release()


# ──────────────────────────────────────────────────────────────────────────
# 事件
# ──────────────────────────────────────────────────────────────────────────
def publish_event(body):
    typ = (body.get("type") or "").strip()
    if not typ:
        return {"ok": False, "error": "缺少 type"}
    key = (body.get("key") or "").strip()
    try:
        ttl = int(body.get("dedup_ttl") or 600)
    except (TypeError, ValueError):
        ttl = 600
    ttl = max(30, min(ttl, 86400))
    occurred = body.get("occurred_at") or _iso()
    payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}
    if key:
        cutoff = _iso(_now() - timedelta(seconds=ttl))
        dup = store.one(
            """SELECT id,received_at FROM events
               WHERE type=? AND key=? AND received_at>=? ORDER BY id DESC LIMIT 1""",
            (typ, key, cutoff))
        if dup:
            return {"ok": True, "deduped": True, "id": dup["id"],
                    "received_at": dup["received_at"]}
    eid = store.execute(
        """INSERT INTO events(type,key,source,payload,occurred_at,received_at,dedup_ttl)
           VALUES(?,?,?,?,?,?,?)""",
        (typ, key, body.get("source") or "", json.dumps(payload, ensure_ascii=False),
         occurred, _iso(), ttl))
    EVENT_POOL.submit(dispatch_event, eid)
    # 事件型任务：命中同一 type 或前缀通配
    for job in store.rows(
            "SELECT * FROM jobs WHERE enabled=1 AND type='event'"):
        sched = (job.get("schedule") or "").strip()
        if sched and (sched == typ or (sched.endswith(".*") and typ.startswith(sched[:-1]))
                      or sched == "*"):
            JOB_POOL.submit(run_job, job["id"], "event")
    return {"ok": True, "deduped": False, "id": eid, "type": typ, "key": key}


def dispatch_event(eid):
    ev = store.one("SELECT * FROM events WHERE id=?", (eid,))
    if not ev:
        return
    subs = store.rows("SELECT * FROM subscriptions WHERE active=1")
    hits, errors = 0, []
    event_obj = {"type": ev["type"], "key": ev["key"], "source": ev["source"],
                 "occurred_at": ev["occurred_at"], "received_at": ev["received_at"],
                 "payload": _json(ev["payload"], {})}
    for s in subs:
        pattern = s.get("event_type") or ""
        if not (pattern == "*" or pattern == ev["type"]
                or (pattern.endswith(".*") and ev["type"].startswith(pattern[:-1]))):
            continue
        try:
            code, resp = _call(s["url"], "POST", event_obj, timeout=5,
                               headers={"X-Event-Type": ev["type"]})
            if 200 <= code < 300:
                hits += 1
            else:
                errors.append("%s → HTTP %s" % (s["name"], code))
        except Exception as exc:                               # noqa: BLE001
            errors.append("%s → %s" % (s["name"], exc))
    note = "订阅 %d 条成功" % hits
    if errors:
        note += "；失败：" + "；".join(errors[:3])
    store.execute("UPDATE events SET dispatched=?, note=? WHERE id=?",
                  (hits, note[:500], eid))


# ──────────────────────────────────────────────────────────────────────────
# 审批
# ──────────────────────────────────────────────────────────────────────────
def _parse_dt(text):
    try:
        dt = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=store.TZ)


def create_approval(body):
    action = (body.get("action") or "").strip()
    title = (body.get("title") or "").strip()
    if not action or not title:
        return {"ok": False, "error": "action / title 必填"}
    risk = (body.get("risk") or "L2").upper()
    if risk not in RISKS:
        risk = "L2"
    try:
        ttl_min = int(body.get("ttl_minutes") or 720)
    except (TypeError, ValueError):
        ttl_min = 720
    ttl_min = max(15, min(ttl_min, 10080))
    now_dt = _now()
    expires = _iso(now_dt + timedelta(minutes=ttl_min))
    payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}
    dry_run = body.get("dry_run") if isinstance(body.get("dry_run"), dict) else {}
    undo = body.get("undo") if isinstance(body.get("undo"), dict) else {}
    ap_id = store.next_approval_id()
    blocked = risk in ("L4", "L5")
    auto = bool(body.get("auto")) and risk in ("L0", "L1") and not blocked
    status = "blocked" if blocked else ("approved" if auto else "pending")
    note = "L4/L5 动作禁止自动执行，只记录" if blocked else ("L0/L1 自动通过" if auto else "")
    store.execute(
        """INSERT INTO approvals(id,app,action,risk,title,payload,dry_run,impact,undo,
                                 target_url,method,status,note,expires_at,created_at,
                                 decided_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (ap_id, body.get("app") or "agent", action, risk, title,
         json.dumps(payload, ensure_ascii=False),
         json.dumps(dry_run, ensure_ascii=False),
         body.get("impact") or "", json.dumps(undo, ensure_ascii=False),
         body.get("target_url") or "", (body.get("method") or "POST").upper(),
         status, note, expires, _iso(),
         _iso() if auto else None))
    store.audit("agent", "approval.create", target=ap_id, after={"action": action,
                                                                "risk": risk},
                approval_id=ap_id)
    return {"ok": True, "id": ap_id, "status": status, "expires_at": expires}


def decide_approval(ap_id, decision, note=""):
    ap = store.one("SELECT * FROM approvals WHERE id=?", (ap_id,))
    if not ap:
        return {"ok": False, "error": "审批不存在"}
    if ap["status"] != "pending":
        return {"ok": False, "error": "当前状态不可决定：%s" % ap["status"]}
    if _parse_dt(ap["expires_at"]) and _parse_dt(ap["expires_at"]) <= _now():
        store.execute("UPDATE approvals SET status='expired' WHERE id=?", (ap_id,))
        return {"ok": False, "error": "审批已过期"}
    if decision not in ("approve", "reject"):
        return {"ok": False, "error": "decision 必须是 approve / reject"}
    status = "approved" if decision == "approve" else "rejected"
    store.execute("UPDATE approvals SET status=?,decided_at=?,note=? WHERE id=?",
                  (status, _iso(), (note or "")[:300] or ap["note"], ap_id))
    store.audit("user", "approval.%s" % decision, target=ap_id,
                before={"status": ap["status"]}, after={"status": status},
                approval_id=ap_id)
    return {"ok": True, "id": ap_id, "status": status}


def execute_approval(ap_id):
    ap = store.one("SELECT * FROM approvals WHERE id=?", (ap_id,))
    if not ap:
        return {"ok": False, "error": "审批不存在"}
    if ap["status"] != "approved":
        return {"ok": False, "error": "未批准动作不能执行（当前 %s）" % ap["status"]}
    if _parse_dt(ap["expires_at"]) and _parse_dt(ap["expires_at"]) <= _now():
        store.execute("UPDATE approvals SET status='expired' WHERE id=?", (ap_id,))
        return {"ok": False, "error": "审批已过期"}
    if not ap["target_url"]:
        return {"ok": False, "error": "该动作没有执行端点，只做审批记录"}
    if ap["risk"] in ("L4", "L5"):
        return {"ok": False, "error": "L4/L5 动作禁止执行"}
    payload = _json(ap["payload"], {})
    try:
        code, resp = _call(ap["target_url"], ap["method"] or "POST", payload,
                           timeout=20,
                           headers={"X-Approval-Id": ap_id, "X-Action": ap["action"]})
        ok = 200 <= code < 300
        err = "" if ok else "HTTP %s: %s" % (code, resp[:300])
    except Exception as exc:                                  # noqa: BLE001
        ok, code, resp, err = False, 0, "", "%s: %s" % (type(exc).__name__, exc)
    status = "executed" if ok else "failed"
    undo_ttl = 600
    try:
        undo_ttl = int(_json(ap["undo"], {}).get("ttl_seconds") or 600)
    except (TypeError, ValueError):
        undo_ttl = 600
    store.execute(
        """UPDATE approvals SET status=?,executed_at=?,undo_expires_at=?,result=?,error=?
           WHERE id=?""",
        (status, _iso(), _iso(_now() + timedelta(seconds=undo_ttl)),
         resp[:3000], err[:1500], ap_id))
    store.audit("agent", "approval.execute", target=ap_id,
                after={"status": status, "http_status": code, "error": err},
                approval_id=ap_id)
    return {"ok": ok, "id": ap_id, "status": status, "http_status": code,
            "error": err, "undo_expires_at": _iso(_now() + timedelta(seconds=undo_ttl))}


def undo_approval(ap_id):
    ap = store.one("SELECT * FROM approvals WHERE id=?", (ap_id,))
    if not ap:
        return {"ok": False, "error": "审批不存在"}
    if ap["status"] != "executed":
        return {"ok": False, "error": "只有已执行的动作才能撤销（当前 %s）" % ap["status"]}
    if _parse_dt(ap["undo_expires_at"]) and _parse_dt(ap["undo_expires_at"]) <= _now():
        return {"ok": False, "error": "撤销窗口已结束"}
    undo = _json(ap["undo"], {})
    target = undo.get("target_url") or ap["target_url"]
    payload = undo.get("payload") or {"action": "undo", "approval_id": ap_id,
                                      "payload": _json(ap["payload"], {})}
    try:
        code, resp = _call(target, undo.get("method") or "POST", payload, timeout=20,
                           headers={"X-Approval-Id": ap_id})
        ok = 200 <= code < 300
        err = "" if ok else "HTTP %s: %s" % (code, resp[:300])
    except Exception as exc:                                  # noqa: BLE001
        ok, code, resp, err = False, 0, "", "%s: %s" % (type(exc).__name__, exc)
    status = "revoked" if ok else "failed"
    store.execute("UPDATE approvals SET status=?,result=?,error=? WHERE id=?",
                  (status, (ap["result"] + " | undo: " + resp)[:3000], err[:1500], ap_id))
    store.audit("user", "approval.undo", target=ap_id,
                after={"status": status, "error": err}, approval_id=ap_id)
    return {"ok": ok, "id": ap_id, "status": status, "error": err}


def expire_approvals():
    cutoff = _iso()
    for ap in store.rows(
            "SELECT id FROM approvals WHERE status IN ('pending','approved') "
            "AND expires_at<=?", (cutoff,)):
        store.execute("UPDATE approvals SET status='expired' WHERE id=?", (ap["id"],))
        store.audit("system", "approval.expire", target=ap["id"],
                    after={"status": "expired"}, approval_id=ap["id"])


def verify_audit():
    import hashlib

    prev = ""
    total = 0
    for rec in store.rows("SELECT * FROM audit ORDER BY id ASC"):
        total += 1
        head = {"run_id": rec["run_id"], "actor": rec["actor"],
                "action": rec["action"], "target": rec["target"],
                "before": _json(rec["before_json"], None) if rec["before_json"] else None,
                "after": _json(rec["after_json"], None) if rec["after_json"] else None,
                "approval_id": rec["approval_id"], "at": rec["at"], "note": ""}
        digest = hashlib.sha256(
            json.dumps(head, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        want = hashlib.sha256((prev + digest).encode("utf-8")).hexdigest()
        if want != rec["hash"]:
            return {"ok": False, "broken_at": rec["id"], "checked": total}
        prev = rec["hash"]
    return {"ok": True, "checked": total, "head": prev}
