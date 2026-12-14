# -*- coding: utf-8 -*-
"""Agent 工具注册表：所有取数只走 DataHub，写入一律走审批。

原则：
- 读工具（L0/L1）可直接调用；
- 写工具（L2+）必须先由 Scheduler 创建审批，批准后才执行；
- 这里不直连业务库，不持有任何账号密码。
"""
import json
import time
import urllib.error
import urllib.request

DATAHUB = "http://127.0.0.1:58023"
SCHEDULER = "http://127.0.0.1:58024"
TODO = "http://127.0.0.1:58004"
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http(url, payload=None, method=None, timeout=12):
    body = None
    hdrs = {"Content-Type": "application/json"}
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body,
                                 method=method or ("POST" if body else "GET"),
                                 headers=hdrs)
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8"))
        except Exception:                                      # noqa: BLE001
            return {"ok": False, "error": "HTTP %s" % e.code}


def metric(name, days=30, fresh=False):
    q = "?days=%d%s" % (days, "&fresh=1" if fresh else "")
    return _http("%s/api/data/metric/%s%s" % (DATAHUB, name, q))


def batch(metrics, days=30):
    return _http("%s/api/data/batch" % DATAHUB,
                 {"metrics": list(metrics)[:10], "days": days})


def apps_status():
    return metric("apps.status")


def create_approval(body):
    return _http("%s/api/approvals" % SCHEDULER, body)


def list_approvals(status=""):
    q = "?status=" + status if status else ""
    return _http("%s/api/approvals%s" % (SCHEDULER, q))


def decide_approval(ap_id, decision, note=""):
    return _http("%s/api/approvals/%s/decide" % (SCHEDULER, ap_id),
                 {"decision": decision, "note": note})


def execute_approval(ap_id):
    return _http("%s/api/approvals/%s/execute" % (SCHEDULER, ap_id), {})


def undo_approval(ap_id):
    return _http("%s/api/approvals/%s/undo" % (SCHEDULER, ap_id), {})


def publish_event(body):
    return _http("%s/api/events/publish" % SCHEDULER, body)


def audit(limit=50):
    return _http("%s/api/audit?limit=%d" % (SCHEDULER, limit))


def todo_create(title, due="", priority="mid", grp="默认", note=""):
    return _http("%s/tasks" % TODO,
                 {"title": title, "due": due, "priority": priority,
                  "grp": grp, "note": note}, timeout=15)


TOOLS = [
    {"name": "metric.get", "title": "读取指标", "risk": "L0", "kind": "read",
     "desc": "从 DataHub 读取单个统一指标（只读）"},
    {"name": "metric.batch", "title": "批量读取", "risk": "L0", "kind": "read",
     "desc": "一次读取最多 10 个指标（晨报/复盘用）"},
    {"name": "info.hotlist", "title": "热榜摘录", "risk": "L1", "kind": "read",
     "desc": "读取热榜前 10 条"},
    {"name": "event.publish", "title": "发布事件", "risk": "L1", "kind": "write",
     "desc": "向调度中心发布事件（不产生外部副作用）"},
    {"name": "todo.create", "title": "新增待办", "risk": "L2", "kind": "write",
     "desc": "创建待办任务，必须先审批"},
    {"name": "approval.request", "title": "提交审批", "risk": "L2", "kind": "write",
     "desc": "把任意动作提交给审批中心"},
]


def tool_meta(name):
    return next((t for t in TOOLS if t["name"] == name), None)


class Step:
    """一个工具调用记录，供前端展示「用了什么数据」。"""

    def __init__(self, name, ok, ms, note=""):
        self.data = {"name": name, "ok": ok, "ms": ms, "note": note}

    def as_dict(self):
        return self.data


def timed(fn, *args, **kwargs):
    t0 = time.time()
    try:
        out = fn(*args, **kwargs)
        return out, Step(fn.__name__, bool(out.get("ok")),
                         int((time.time() - t0) * 1000)),
    except Exception as exc:                                    # noqa: BLE001
        return {"ok": False, "error": str(exc)}, Step(
            fn.__name__, False, int((time.time() - t0) * 1000), str(exc))
