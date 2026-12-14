# -*- coding: utf-8 -*-
"""待办事项 · 飞书通知（每日提醒 + 单条 🔔 提醒）

分工：通知中枢（主进程 :58990）管「推不推、推几条、什么时候推」的全局策略
（免打扰 / 限流 / 去重 / 飞书通道）；但「今天有哪些待办」这个数据只有 todo
服务知道（todo.db 的读写都归它）。所以 todo 每天到点**攒好内容**，作为一条
事件 POST 给中枢，策略层完全沿用现成的，不另起炉灶。

链路：本线程（:58004）→ POST 工作台 /api/notify/event → 中枢队列 → 飞书卡片。

两种推送，区别只在「谁点的」：

1. **每日汇总**（``todo.daily_reminder``）：全量逾期 + 今日到期，攒成一张卡。
2. **单条 🔔 提醒**（``todo.task_remind``）：用户在某条任务上点了铃铛，
   这条任务到期/逾期时**单独**推一张卡给他 —— 只推他关心的那一条。

幂等：当天发过（或放弃）就记进 data/todo/notify_state.json，线程重启也不会重发。
单条提醒的幂等记在 tasks.notify_sent（存的是日期），同一条当天只推一次。
没内容不打扰：既无逾期也无今日到期时，当天直接静默跳过。
"""
import datetime
import json
import os
import sqlite3
import threading
import time
import urllib.request

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DB_PATH = os.path.join(BASE_DIR, "data", "todo", "todo.db")
STATE_PATH = os.path.join(BASE_DIR, "data", "todo", "notify_state.json")
LOG_PATH = os.path.join(BASE_DIR, "data", "todo", "notify_log.txt")
NOTIFY_CFG = os.path.join(BASE_DIR, "data", "setting", "notify.json")
EVENT_URL = "http://127.0.0.1:58990/api/notify/event"
SEND_URL = "http://127.0.0.1:58990/api/notify/send"

CHECK_INTERVAL = 30        # 线程轮询间隔（秒）
MAX_FAIL_RETRY = 10        # 当天投递连续失败这么多次就放弃，别空转一整天

# 本机进程的 urllib 会读环境变量里的 HTTP_PROXY，127.0.0.1 会被劫持成 502 —— 必须绕开
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_lock = threading.Lock()
_started = False


# ---------------------------------------------------------------- 配置与状态
def _cfg():
    """读 notify.json 的 todo 节（每次实时读盘，改文件即时生效）。"""
    todo = {}
    try:
        with open(NOTIFY_CFG, "r", encoding="utf-8") as f:
            todo = (json.load(f).get("todo") or {})
    except Exception:                                            # noqa: BLE001
        pass
    if not isinstance(todo, dict):
        todo = {}
    return {"enabled": todo.get("enabled", True),
            "reminder_at": todo.get("reminder_at") or "08:10"}


def _state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:                                            # noqa: BLE001
        return {}


def _save_state(state):
    try:
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        with open(STATE_PATH, "w", encoding="utf-8", newline="") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception:                                            # noqa: BLE001
        pass


def _log_line(text):
    """todo 侧自己的小流水（中枢侧的投递结果看 notify_log.jsonl）。"""
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8", newline="") as f:
            f.write("%s %s\n" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), text))
    except Exception:                                            # noqa: BLE001
        pass


def _parse_hhmm(text, fallback):
    try:
        parts = str(text).split(":")
        return int(parts[0]) % 24, int(parts[1]) % 60
    except Exception:                                            # noqa: BLE001
        return fallback


# ---------------------------------------------------------------- 取数
def collect(today):
    """汇总今天值得提醒的内容（与 todo_api 的统计口径一致：只看未完成任务）。"""
    out = {"overdue": [], "today_due": [], "high": [],
           "daily_total": 0, "daily_done": 0}
    conn = sqlite3.connect(DB_PATH, timeout=8)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=4000")
        # 逾期（含目标下的子任务 —— 它们逾期了同样该被看见）
        # repeat_off=1 的定时任务被「置灰取消」了，不算逾期，别推进提醒卡
        for r in conn.execute(
                "SELECT title, due FROM tasks "
                "WHERE done=0 AND due<>'' AND due<? AND repeat_off=0 ORDER BY due, id",
                (today,)):
            out["overdue"].append({"title": r["title"], "due": r["due"]})
        # 今日到期
        for r in conn.execute(
                "SELECT title, priority FROM tasks "
                "WHERE done=0 AND due=? ORDER BY id", (today,)):
            out["today_due"].append({"title": r["title"], "priority": r["priority"]})
        # 高优先级未完成
        for r in conn.execute(
                "SELECT title FROM tasks WHERE done=0 AND priority='high' ORDER BY id"):
            out["high"].append({"title": r["title"]})
        # 打卡进度
        out["daily_total"] = conn.execute(
            "SELECT COUNT(*) FROM dailies WHERE enabled=1").fetchone()[0]
        out["daily_done"] = conn.execute(
            "SELECT COUNT(*) FROM daily_logs l JOIN dailies d ON d.id=l.daily_id "
            "WHERE d.enabled=1 AND l.log_date=? AND l.done=1", (today,)).fetchone()[0]
    finally:
        conn.close()
    return out


def _has_content(snap):
    """没逾期也没今日到期就不打扰（高优挂着不算急事，明天再说）。"""
    return bool(snap.get("overdue") or snap.get("today_due"))


def build_payload(today, snap, dedup_date=None):
    """组装投给通知中枢的事件。dedup_date 缺省用当天（天然一天只发一次）。"""
    return {
        "app": "todo",
        "event": "todo.daily_reminder",
        "level": "info",
        "template": "todo_daily",
        "title": "今日待办 %s" % today[5:],
        "data": {"date": today, **snap},
        "dedup_key": "todo:daily:%s" % (dedup_date or today),
    }


def emit(payload):
    """投给通知中枢（中枢异步发送，这里只确认入队成功）。"""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(EVENT_URL, data=data, method="POST",
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    with _opener.open(req, timeout=8) as resp:
        body = json.loads(resp.read().decode("utf-8") or "{}")
    return bool(body.get("ok")), body.get("msg") or ""


def send_now(payload):
    """**同步**发一张卡给中枢，返回 (ok, 说明)。

    与 ``emit`` 的区别：emit 是异步入队（适合定时触发的业务事件，
    要被免打扰/限流管着）；send_now 是直发并等结果 ——
    用户当场点了铃铛，就要立刻知道成没成，不能先说「已推送」再悄悄失败。
    """
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(SEND_URL, data=data, method="POST",
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    with _opener.open(req, timeout=20) as resp:
        body = json.loads(resp.read().decode("utf-8") or "{}")
    return bool(body.get("ok")), body.get("msg") or ""


# ---------------------------------------------------------------- 单条 🔔 提醒
def _days_left(due, today):
    """距今天几天（负数 = 已经逾期几天）。没有截止日返回 None。"""
    if not due:
        return None
    try:
        d = datetime.date.fromisoformat(str(due)[:10])
        t = datetime.date.fromisoformat(today)
    except ValueError:
        return None
    return (d - t).days


def task_card_data(task, today, kind="due"):
    """一条任务 → 卡片模板变量。kind: "on"（刚点亮）/ "due"（到期提醒）。"""
    due = str(task.get("due") or "")[:10]
    note = (task.get("note") or "").strip()
    return {
        "id": task.get("id"),
        "title": task.get("title") or "(无标题)",
        "due": due,
        "note": note,
        "grp": (task.get("grp") or "").strip(),
        "priority_label": {"high": "高", "mid": "中", "low": "低"}.get(
            task.get("priority") or "", task.get("priority") or ""),
        "days_left": _days_left(due, today),
        "kind": kind,
    }


def build_task_payload(task, today, kind="due"):
    """组装投给通知中枢的单条任务事件。"""
    return {
        "app": "todo",
        "event": "todo.task_remind",
        "level": "info",
        "template": "todo_task",
        "title": "待办提醒：%s" % (task.get("title") or ""),
        "data": task_card_data(task, today, kind),
        # 同一条任务当天只推一次（中枢侧还有 10 分钟去重窗口，这里是更粗的一层）
        "dedup_key": "todo:task:%s:%s" % (task.get("id"), today),
    }


def push_task_card(task, kind="on"):
    """立刻把一条任务做成卡片发出去（同步）。返回 (ok, 说明)。"""
    today = datetime.date.today().isoformat()
    payload = build_task_payload(task, today, kind)
    try:
        return send_now(payload)
    except Exception as exc:                                     # noqa: BLE001
        return False, "通知中枢没运行？（%s）" % type(exc).__name__


def collect_subscribed(today):
    """所有点了 🔔 且还没完成的任务（到期提醒的候选）。"""
    out = []
    conn = sqlite3.connect(DB_PATH, timeout=8)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=4000")
        for r in conn.execute(
                "SELECT * FROM tasks WHERE notify=1 AND done=0 ORDER BY due='' , due, id"):
            d = dict(r)
            d["due"] = (d.get("due") or "")[:10]
            out.append(d)
    finally:
        conn.close()
    return out


def mark_sent(tid, date_str):
    """记下这条任务今天已经推过了（同一条当天不再推）。"""
    try:
        conn = sqlite3.connect(DB_PATH, timeout=8)
        try:
            conn.execute("PRAGMA busy_timeout=4000")
            conn.execute("UPDATE tasks SET notify_sent=? WHERE id=?", (date_str, tid))
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:                                     # noqa: BLE001
        _log_line("mark_sent 失败：%s: %s" % (type(exc).__name__, exc))


def _run_subscribed(today):
    """到期/逾期的订阅任务，各推一张单条卡。

    触发条件：铃铛开着 + 没完成 + 有截止日 + 已经到期或逾期 + 今天还没推过。
    没截止日的任务没有触发点 —— 不硬编一个（比如「今天推一次」），那是猜。
    """
    for task in collect_subscribed(today):
        due = task.get("due") or ""
        if not due or due > today:
            continue                       # 还没到期
        if (task.get("notify_sent") or "") == today:
            continue                       # 今天已经推过了
        payload = build_task_payload(task, today, "due")
        try:
            ok, msg = emit(payload)
        except Exception as exc:                                 # noqa: BLE001
            ok, msg = False, "%s: %s" % (type(exc).__name__, exc)
        if ok:
            mark_sent(task["id"], today)
            _log_line("已推送单条提醒：%s（%s）" % (task.get("title") or "", due))
        else:
            _log_line("单条提醒入队失败：%s（%s）" % (task.get("title") or "", msg))


# ---------------------------------------------------------------- 定时线程
def _loop():
    while True:
        try:
            cfg = _cfg()
            if cfg.get("enabled", True):
                now = datetime.datetime.now()
                today = now.date().isoformat()
                _run_daily(cfg, now, today)
                _run_subscribed(today)
        except Exception as exc:                                 # noqa: BLE001
            _log_line("error: %s: %s" % (type(exc).__name__, exc))
        time.sleep(CHECK_INTERVAL)


def _run_daily(cfg, now, today):
    """每日汇总提醒：到点把「逾期 + 今日到期」攒成一条投给中枢。"""
    hh, mm = _parse_hhmm(cfg.get("reminder_at"), (8, 10))
    if now.hour * 60 + now.minute < hh * 60 + mm:
        return
    state = _state()
    if state.get("last_date") == today:
        return
    snap = collect(today)
    if not _has_content(snap):
        state["last_date"] = today       # 没内容也记一笔，别整天空查
        state.pop("fails", None)
        _save_state(state)
        return
    ok, msg = emit(build_payload(today, snap))
    if ok:
        state["last_date"] = today
        state.pop("fails", None)
        _save_state(state)
        _log_line("已投递提醒（逾期 %d 今日 %d）"
                  % (len(snap["overdue"]), len(snap["today_due"])))
        return
    fails = int(state.get("fails") or 0) + 1
    if fails >= MAX_FAIL_RETRY:
        state["last_date"] = today
        state.pop("fails", None)
        _log_line("投递连续失败 %d 次，今天放弃：%s" % (fails, msg))
    else:
        state["fails"] = fails
    _save_state(state)


def ensure_worker():
    """启动每日提醒线程（幂等，server.py 启动时调一次）。"""
    global _started
    with _lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_loop, name="todo-notify", daemon=True).start()
