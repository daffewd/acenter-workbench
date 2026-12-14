# -*- coding: utf-8 -*-
"""
待办事项应用后端（已从 personal/todo 迁移为工作台内建应用）。
- 数据库：gongzuotai/data/todo.db（应用自有数据，读写均在本模块完成）
- 挂载：server.py 以 Blueprint 注册，路由前缀 /api/todo
- 统计（逾期 / 今日到期 / 完成率等）全部在后端算好，前端只渲染
- 笔记：notes 表（备忘录式长文本），AI 分析走「设置 → 模型配置」下发的渠道+模型
  （读 data/setting/llm.json 的 apps.todo，缺省回落 default_provider；改配置无需重启）
"""
import os
import re
import sys
import time
import json
import uuid
import calendar
import sqlite3
import datetime
import urllib.request
import urllib.error
from urllib.parse import urlparse

from flask import Blueprint, jsonify, request, send_from_directory

import map_tencent as mapt

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# 工作台用量埋点（system/setting/llm_usage.py）。子应用以 system/todo 为 cwd 启动，
# 仓库根不在 sys.path，这里补一次；拿不到就退化成「不记账」，绝不影响笔记 AI 本身。
try:
    if BASE_DIR not in sys.path:
        sys.path.insert(0, BASE_DIR)
    from system.setting.llm_usage import record_resp as _usage_record
except Exception:                                        # pragma: no cover
    _usage_record = None
DB_PATH = os.path.join(BASE_DIR, "data", "todo", "todo.db")
LLM_CFG = os.path.join(BASE_DIR, "data", "setting", "llm.json")
UPLOAD_DIR = os.path.join(BASE_DIR, "data", "todo", "uploads")   # 任务图片（截图）落盘目录
IMG_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg")
IMG_MAX = 12 * 1024 * 1024      # 单张上限 12MB，够放长截图

PRIORITIES = ("high", "mid", "low")
REPEAT_FREQS = ("daily", "weekly", "monthly", "yearly")
WD_NAMES = ("一", "二", "三", "四", "五", "六", "日")   # isoweekday 1=周一 … 7=周日
AI_TIMEOUT = 60             # 分析整段笔记较慢，给足超时
NOTE_MAX = 20000            # 单篇笔记正文上限（字符）
AI_INPUT_MAX = 6000         # 送给模型的正文上限，超出截断，避免超 token

bp = Blueprint("todo_app", __name__)


# ---------------------------------------------------------------- 基础
def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=8)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=4000")
    return conn


def init_db():
    """笔记表按需建表 + 任务表增量加列（repeat_* 为 2026-10-23 新增的定时任务字段）。"""
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS notes (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                title      TEXT NOT NULL DEFAULT '',
                content    TEXT NOT NULL DEFAULT '',
                pinned     INTEGER NOT NULL DEFAULT 0,
                ai_result  TEXT NOT NULL DEFAULT '',
                ai_model   TEXT NOT NULL DEFAULT '',
                ai_at      TEXT NOT NULL DEFAULT '',
                created_at TEXT DEFAULT (datetime('now','localtime')),
                updated_at TEXT DEFAULT (datetime('now','localtime'))
            )
        """)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(tasks)")}
        if "repeat_rule" not in cols:
            # 重复规则（JSON 文本，空串 = 一次性任务）
            conn.execute("ALTER TABLE tasks ADD COLUMN repeat_rule TEXT NOT NULL DEFAULT ''")
        if "repeat_from" not in cols:
            # 自动续出的实例指向「被完成的那一条」，用于防止重复点勾造出一堆副本
            conn.execute("ALTER TABLE tasks ADD COLUMN repeat_from INTEGER NOT NULL DEFAULT 0")
        if "progress_manual" not in cols:
            # 手填进度（0-100）：NULL = 按子任务的末级完成率自动算；有值 = 手动覆盖
            conn.execute("ALTER TABLE tasks ADD COLUMN progress_manual INTEGER")
        if "notify" not in cols:
            # 单条任务的提醒开关（界面上的 🔔）：点亮 = 这条到期时单独推一条飞书给你
            conn.execute("ALTER TABLE tasks ADD COLUMN notify INTEGER NOT NULL DEFAULT 0")
        if "notify_sent" not in cols:
            # 已经推过提醒的日期（当天只推一次）：轮询线程每 30 秒跑一次，不记就会反复推
            conn.execute("ALTER TABLE tasks ADD COLUMN notify_sent TEXT NOT NULL DEFAULT ''")
        if "repeat_off" not in cols:
            # 定时任务「置灰取消」：1 = 这一条不再自动续、也不算逾期（点一下恢复）；规则本身还在，不删
            conn.execute("ALTER TABLE tasks ADD COLUMN repeat_off INTEGER NOT NULL DEFAULT 0")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_repeat_from ON tasks(repeat_from)")

        # OKR：目标 = 一个 O，下面挂 KR（进度 0-100，不是「做完/没做」两档）
        conn.execute("""
            CREATE TABLE IF NOT EXISTS goal_krs (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                goal_id    INTEGER NOT NULL,
                title      TEXT NOT NULL DEFAULT '',
                progress   INTEGER NOT NULL DEFAULT 0,
                due        TEXT NOT NULL DEFAULT '',
                weight     INTEGER NOT NULL DEFAULT 1,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now','localtime'))
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_goal_krs ON goal_krs(goal_id)")

        # 参考链接 / 图片：挂在任意对象上（任务/目标/KR/计划/季度/笔记/打卡）。
        # kind='link' 存外链，kind='image' 存 /uploads/xxx；at 是「时间节点」，
        # 有 at 的链接走时间轴（changelog 样式），没有的当普通链接行。
        conn.execute("""
            CREATE TABLE IF NOT EXISTS files (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_type TEXT NOT NULL DEFAULT 'task',
                owner_id   INTEGER NOT NULL,
                kind       TEXT NOT NULL DEFAULT 'link',
                url        TEXT NOT NULL DEFAULT '',
                title      TEXT NOT NULL DEFAULT '',
                note       TEXT NOT NULL DEFAULT '',
                at         TEXT NOT NULL DEFAULT '',
                size       INTEGER NOT NULL DEFAULT 0,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now','localtime'))
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_files_owner ON files(owner_type, owner_id)")
        os.makedirs(UPLOAD_DIR, exist_ok=True)
        # 老表 task_files → 通用 files（一次性迁移完就删表，避免两套并存）
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_files'").fetchone():
            conn.execute("""INSERT INTO files
                            (owner_type, owner_id, kind, url, title, note, at, size, sort_order, created_at)
                            SELECT 'task', task_id, kind, url, title, note, at, size, sort_order, created_at
                            FROM task_files""")
            conn.execute("DROP TABLE task_files")

        # 计划的 OKR 复用库里的 plan_okrs（objective 分组 + key_result），补上日期与权重
        pcols = {r["name"] for r in conn.execute("PRAGMA table_info(plan_okrs)")}
        if pcols:
            if "due" not in pcols:
                conn.execute("ALTER TABLE plan_okrs ADD COLUMN due TEXT NOT NULL DEFAULT ''")
            if "weight" not in pcols:
                conn.execute("ALTER TABLE plan_okrs ADD COLUMN weight INTEGER NOT NULL DEFAULT 1")

        # ---- 旅游规划（第 6 个 tab）：行程 = 有起止日期的一次事件 ----
        # 行程里的「要办的事」不另建表，直接挂到 tasks.trip_id 上，复用截止日/优先级/提醒。
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trips (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                title        TEXT    NOT NULL DEFAULT '',
                dest         TEXT    NOT NULL DEFAULT '',
                start_date   TEXT    NOT NULL DEFAULT '',
                end_date     TEXT    NOT NULL DEFAULT '',
                status       TEXT    NOT NULL DEFAULT 'idea',
                currency     TEXT    NOT NULL DEFAULT 'CNY',
                budget_total REAL    NOT NULL DEFAULT 0,
                people       INTEGER NOT NULL DEFAULT 1,
                note         TEXT    NOT NULL DEFAULT '',
                sort_order   INTEGER NOT NULL DEFAULT 0,
                created_at   TEXT    DEFAULT (datetime('now','localtime')),
                updated_at   TEXT    DEFAULT (datetime('now','localtime'))
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trip_days (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                trip_id   INTEGER NOT NULL,
                day_index INTEGER NOT NULL,
                title     TEXT    NOT NULL DEFAULT '',
                note      TEXT    NOT NULL DEFAULT '',
                UNIQUE(trip_id, day_index)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trip_items (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                trip_id    INTEGER NOT NULL,
                day_index  INTEGER NOT NULL DEFAULT 1,
                time       TEXT    NOT NULL DEFAULT '',
                title      TEXT    NOT NULL DEFAULT '',
                kind       TEXT    NOT NULL DEFAULT 'sight',
                place      TEXT    NOT NULL DEFAULT '',
                minutes    INTEGER NOT NULL DEFAULT 0,
                cost       REAL    NOT NULL DEFAULT 0,
                status     TEXT    NOT NULL DEFAULT 'idea',
                note       TEXT    NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT    DEFAULT (datetime('now','localtime'))
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_trip_items ON trip_items(trip_id, day_index)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trip_budget (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                trip_id  INTEGER NOT NULL,
                category TEXT    NOT NULL,
                plan     REAL    NOT NULL DEFAULT 0,
                actual   REAL    NOT NULL DEFAULT 0,
                UNIQUE(trip_id, category)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trip_checklist (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                trip_id    INTEGER NOT NULL,
                grp        TEXT    NOT NULL DEFAULT '其他',
                title      TEXT    NOT NULL DEFAULT '',
                done       INTEGER NOT NULL DEFAULT 0,
                sort_order INTEGER NOT NULL DEFAULT 0
            )
        """)
        tcols = {r["name"] for r in conn.execute("PRAGMA table_info(tasks)")}
        if "trip_id" not in tcols:
            # 属于哪个行程（0 = 不属于任何行程）。删行程不删任务，只把它置 0。
            conn.execute("ALTER TABLE tasks ADD COLUMN trip_id INTEGER NOT NULL DEFAULT 0")
        # 旅游地图：地点名 → 坐标的缓存表（见 map_tencent.py）
        mapt.init_geo_table(conn)
        conn.commit()


init_db()


def _today():
    return datetime.date.today().isoformat()


def _due_label(due, today):
    """截止日期展示文案（后端算好，前端直接显示）。"""
    if not due:
        return "无期限"
    if due < today:
        return f"逾期 {due[5:]}"
    if due == today:
        return "今天"
    return due[5:]


# ---------------------------------------------------------------- 定时任务（重复规则）
# 规则存成 JSON 文本：{"f":"weekly","n":1,"byday":[1,3],"md":0,"until":""}
#   f     频率 daily / weekly / monthly / yearly
#   n     间隔（每 n 天 / n 周 / n 月 / n 年），>=1
#   byday 周几（1=周一 … 7=周日），仅 weekly；存库时已按基准日期补全，空数组不会出现
#   md    每月几号（1-31，-1=月末），仅 monthly；存库时已按基准日期补全
#   until 结束日期（含当天），空串 = 一直重复
# yearly 的「月-日」不单独存，直接跟截止日期的月日走（改 due 即改周年日），所以标签也要传 due。
def _as_date(text):
    try:
        return datetime.datetime.strptime(str(text)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _norm_rule(raw, base_due=""):
    """收敛成合法规则；不重复返回 None。byday / md 缺省时按基准日期（due，缺省今天）补全。"""
    if not isinstance(raw, dict):
        return None
    f = str(raw.get("f") or "").strip().lower()
    if f not in REPEAT_FREQS:
        return None
    try:
        n = int(raw.get("n") or 1)
    except (TypeError, ValueError):
        n = 1
    n = max(1, min(n, 365))
    base = _as_date(base_due) or datetime.date.today()
    byday = []
    for d in (raw.get("byday") or []):
        try:
            d = int(d)
        except (TypeError, ValueError):
            continue
        if 1 <= d <= 7 and d not in byday:
            byday.append(d)
    byday.sort()
    if f == "weekly" and not byday:
        byday = [base.isoweekday()]
    try:
        md = int(raw.get("md") if raw.get("md") not in (None, "") else 0)
    except (TypeError, ValueError):
        md = 0
    if md != -1 and not (1 <= md <= 31):
        md = base.day                     # 0 / 越界都退回基准日期的「日」
    if f != "monthly":
        md = 0
    until = str(raw.get("until") or "").strip()[:10]
    if until and not _as_date(until):
        until = ""
    if until and until < base.isoformat():
        until = ""                        # 结束日早于起点视作没填，避免建完就失效
    return {"f": f, "n": max(n, 1), "byday": byday if f == "weekly" else [],
            "md": md if f == "monthly" else 0, "until": until}


def _parse_rule(text):
    if not text:
        return None
    try:
        return _norm_rule(json.loads(text))
    except (ValueError, TypeError):
        return None


def _dump_rule(rule):
    return json.dumps(rule, ensure_ascii=False, separators=(",", ":")) if rule else ""


def _repeat_label(rule, due=""):
    """人话标签（列表行与弹窗预览共用一套口径）。"""
    if not rule:
        return ""
    f, n = rule["f"], rule["n"]
    if f == "daily":
        return "每天" if n == 1 else "每 %d 天" % n
    if f == "weekly":
        names = "、".join("周" + WD_NAMES[d - 1] for d in (rule.get("byday") or []))
        if not names:
            return "每周"
        return ("每%s" % names) if n == 1 else ("每 %d 周的%s" % (n, names))
    if f == "monthly":
        md = rule.get("md") or 0
        if md == -1:
            return "每月末" if n == 1 else ("每 %d 个月月末" % n)
        return ("每月 %d 日" % md) if n == 1 else ("每 %d 个月 %d 日" % (n, md))
    base = _as_date(due) or datetime.date.today()
    tail = "%02d-%02d" % (base.month, base.day)
    return ("每年 %s" % tail) if n == 1 else ("每 %d 年的 %s" % (n, tail))


def _month_date(year, month, md):
    last = calendar.monthrange(year, month)[1]
    return datetime.date(year, month, last if md == -1 else min(max(md, 1), last))


def _next_occurrence(rule, base):
    """严格晚于 base 的下一个发生日。"""
    f, n = rule["f"], rule["n"]
    if f == "daily":
        return base + datetime.timedelta(days=n)
    if f == "weekly":
        days = sorted(rule.get("byday") or []) or [base.isoweekday()]
        for d in days:                       # 还在本周内
            cand = base + datetime.timedelta(days=d - base.isoweekday())
            if cand > base:
                return cand
        anchor = base + datetime.timedelta(weeks=n)
        monday = anchor - datetime.timedelta(days=anchor.isoweekday() - 1)
        return monday + datetime.timedelta(days=days[0] - 1)
    if f == "monthly":
        md = rule.get("md") or base.day
        cur, step = _month_date(base.year, base.month, md), 0
        for _ in range(480):                 # 最多往前找 40 年，防死循环
            if cur > base:
                return cur
            step += n
            anchor = datetime.date(base.year, base.month, 1)
            y = anchor.year + (anchor.month - 1 + step) // 12
            m = (anchor.month - 1 + step) % 12 + 1
            cur = _month_date(y, m, md)
        return cur
    # yearly：同月同日，2-29 落不到就取当月最后一天
    cur = base
    for _ in range(400):
        y = cur.year + n
        last = calendar.monthrange(y, base.month)[1]
        cur = datetime.date(y, base.month, min(base.day, last))
        if cur > base:
            return cur
    return cur


def _next_due(rule, due, today=None):
    """下一次的截止日：先从 due 往后推一格，推出来已经过期就继续推到今天之后。

    这样「逾期很久才打勾」不会一次性补出一串假实例，也不会生成一条建完就逾期的任务。
    越过 until 时返回空串 = 这个重复系列到此结束。
    """
    if not rule:
        return ""
    today = today or datetime.date.today()
    base = _as_date(due) or today
    nxt = _next_occurrence(rule, base)
    for _ in range(4000):
        if nxt > today:
            break
        nxt = _next_occurrence(rule, nxt)
    if rule.get("until") and nxt.isoformat() > rule["until"]:
        return ""
    return nxt.isoformat()


# ---------------------------------------------------------------- 任务时间段
# 备注里常直接写一段时间（国考流程这类：「2026-10-15 08:00 至 2026-10-26 18:00」）。
# 这类任务在下钻面板里按时间轴展示，圆点颜色 = 状态：已完成绿 / 进行中蓝 / 未完成灰。
# 解析不出就返回 None（不猜），那条任务照旧只当普通行。
_RE_SPAN_DT = re.compile(
    r"(?:(\d{4})\s*[-/.年]\s*)?(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?"
    r"(?:\s*(\d{1,2})\s*[:：]\s*(\d{2}))?")


def _parse_span(note, done=False):
    """从备注里解析时间段 → {start,end,label,phase}；只认「日期(+时间)」两个端点。"""
    toks = []
    for m in _RE_SPAN_DT.finditer(note or ""):
        y, mo, d, hh, mi = m.groups()
        toks.append((int(y) if y else None, int(mo), int(d),
                     int(hh) if hh else None, int(mi) if mi else None))
        if len(toks) >= 2:
            break
    if not toks:
        return None
    base = next((t[0] for t in toks if t[0]), datetime.date.today().year)

    def mk(t, tail):
        try:
            dt = datetime.datetime(t[0] or base, t[1], t[2])
        except ValueError:
            return None
        hh, mi = t[3], t[4]
        if hh is None:                       # 只写日期 → 起点 00:00 / 终点 23:59
            hh, mi = (23, 59) if tail else (0, 0)
        if hh >= 24:                         # 「24:00」顺延到次日 00:00
            dt += datetime.timedelta(days=1)
            hh, mi = 0, 0
        return dt.replace(hour=hh, minute=mi)

    start = mk(toks[0], False)
    end = mk(toks[1], True) if len(toks) > 1 else mk(toks[0], True)
    if not start or not end or end < start:
        return None
    now = datetime.datetime.now()
    phase = "done" if done else ("doing" if start <= now <= end else "todo")

    def lab(dt, with_time):
        s = dt.strftime("%m-%d") if dt.year == now.year else dt.strftime("%Y-%m-%d")
        return (s + " " + dt.strftime("%H:%M")) if with_time else s

    end_time = (toks[1][3] is not None) if len(toks) > 1 else False
    end_lab = lab(end, end_time)
    if end_time and toks[1][3] >= 24:       # 原文写的是 24:00 → 按「当天 24:00」显示，别写成次日 00:00
        day = end - datetime.timedelta(days=1)
        s = day.strftime("%m-%d") if day.year == now.year else day.strftime("%Y-%m-%d")
        end_lab = s + " 24:00"
    if start.date() == end.date() and not (end_time and toks[1][3] >= 24):
        label = "%s → %s" % (lab(start, True), end.strftime("%H:%M"))
    else:
        label = "%s → %s" % (lab(start, toks[0][3] is not None), end_lab)
    return {"start": start.strftime("%Y-%m-%d %H:%M"),
            "end": end.strftime("%Y-%m-%d %H:%M"),
            "label": label, "phase": phase}


# 列表排序：一律按截止日由近到远（逾期/今天到期的自然浮在最上面），没填日期的垫底，同一天新建的在前。
# 已完成的仍沉底（done ASC 打头）—— 否则历史任务会把当天要做的挤下去。
# 2026-12-13 老大要求「按时间排序所有事件」→ 去掉优先级排序，不再按 grp/优先级分块。
_PRI_ORDER = "CASE priority WHEN 'high' THEN 0 WHEN 'mid' THEN 1 ELSE 2 END"


def _task_row(r, today):
    d = dict(r)
    d["done"] = bool(d["done"])
    d["priority_label"] = {"high": "高", "mid": "中", "low": "低"}.get(d["priority"], d["priority"])
    # 定时任务被「置灰取消」（repeat_off=1）后就不算逾期：那天没做是这个系列已经停了，不是欠账。
    d["repeat_off"] = bool(d.get("repeat_off"))
    d["overdue"] = bool(d["due"] and not d["done"] and d["due"] < today and not d["repeat_off"])
    if d["done"]:
        d["due_label"] = ""
    elif d["repeat_off"] and d["due"] and d["due"] < today:
        d["due_label"] = d["due"][5:]           # 停掉的只显示日期，别挂「逾期」二字
    else:
        d["due_label"] = _due_label(d["due"], today)
    d["notify"] = bool(d.get("notify"))          # 🔔 是否已开启单条提醒
    rule = _parse_rule(d.pop("repeat_rule", ""))
    d["repeat"] = rule                     # 编辑弹窗回填用（结构化）
    d["repeat_label"] = _repeat_label(rule, d["due"])
    return d


def _stats(conn):
    today = _today()
    row = conn.execute("""
        SELECT COUNT(*) total,
               SUM(done) done_n,
               SUM(CASE WHEN done=0 THEN 1 ELSE 0 END) open_n,
               SUM(CASE WHEN done=0 AND due<>'' AND due=:t THEN 1 ELSE 0 END) today_due,
               SUM(CASE WHEN done=0 AND due<>'' AND due<:t AND repeat_off=0 THEN 1 ELSE 0 END) overdue,
               SUM(CASE WHEN done=0 AND priority='high' THEN 1 ELSE 0 END) high_open
        FROM tasks WHERE parent_type=''
    """, {"t": today}).fetchone()
    total, done_n = row["total"] or 0, row["done_n"] or 0
    return {
        "total": total, "open": row["open_n"] or 0, "done": done_n,
        "today_due": row["today_due"] or 0, "overdue": row["overdue"] or 0,
        "high_open": row["high_open"] or 0,
        "completion": round(done_n * 100 / total) if total else 0,
    }


def _streak(conn, daily_id):
    """连续打卡天数：从今天（未打卡则从昨天）向前数连续 done 的天数。"""
    cur = datetime.date.today()
    row = conn.execute("SELECT 1 FROM daily_logs WHERE daily_id=? AND log_date=? AND done=1",
                       (daily_id, cur.isoformat())).fetchone()
    if not row:
        cur -= datetime.timedelta(days=1)
    n = 0
    for _ in range(3660):
        if conn.execute("SELECT 1 FROM daily_logs WHERE daily_id=? AND log_date=? AND done=1",
                        (daily_id, cur.isoformat())).fetchone():
            n += 1
            cur -= datetime.timedelta(days=1)
        else:
            break
    return n


def _task_node(conn, r, today, files=None):
    """任务行 + 递归挂上子任务 + 参考链接/图片（下钻面板逐层展开用）。"""
    d = _task_row(r, today)
    kids = [_task_node(conn, c, today, files) for c in conn.execute(
        "SELECT * FROM tasks WHERE parent_type='task' AND parent_id=? ORDER BY done, due='', due, id",
        (r["id"],))]
    d["children"] = kids
    d["child_total"] = len(kids)
    d["child_done"] = sum(1 for c in kids if c["done"])
    d["span"] = _parse_span(d.get("note"), d["done"])   # 备注里写了时间段 → 面板里按时间轴展示
    # 整棵子树的进度：按「末级任务」加权平均，权重 = 该子树里的末级任务数。
    # 只看直接子任务会失真 —— 子任务常是容器（自己没有实际工作量），进度会被它稀释。
    if kids:
        weight = sum(c["leaf_total"] for c in kids)
        acc = sum(c["progress"] * c["leaf_total"] for c in kids)
        auto = round(acc / weight) if weight else 0
        leaf_total = weight
        leaf_done = sum(c["leaf_done"] for c in kids)
        if d["done"]:
            auto = 100                      # 自己勾了就算整体完成
    else:
        leaf_total, leaf_done = 1, 1 if d["done"] else 0
        auto = 100 if d["done"] else 0
    d["leaf_total"] = leaf_total
    d["leaf_done"] = leaf_done
    d["progress_auto"] = auto
    manual = d.get("progress_manual")
    d["progress_manual"] = manual if manual is not None else None
    # 手填值优先；没填就用手算的（父级还会把它算进自己的加权平均里）
    d["progress"] = int(manual) if manual is not None else auto
    d.update((files or {}).get(("task", r["id"]), EMPTY_FILES))
    return d


def _groups(conn):
    return [r["grp"] for r in conn.execute(
        "SELECT DISTINCT grp FROM tasks WHERE parent_type='' ORDER BY grp")]


# ---------------------------------------------------------------- 参考链接 / 图片
# 设计要点：链接的「说明」里经常自带时间（"2 小时前"、"10 月 20 日更新"、"3 天前"），
# 这类链接按时间轴（changelog 样式）排；说明里没有时间的，退化成普通链接行。
# 解析全部在后端做：前端只拿 at / at_label / note_text 三个现成字段。

_RE_ABS_DASH = re.compile(r"(20\d{2})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*(\d{1,2})")
_RE_ABS_CN = re.compile(r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?")
_RE_MD = re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日")
_RE_CN_AGO = re.compile(r"(\d{1,3})\s*(分钟|小时|天|周|个半月|个月|月|年)\s*前")
_RE_EN_AGO = re.compile(
    r"(\d{1,3})\s*(minutes?|mins?|hours?|hrs?|days?|weeks?|months?|years?)\s*ago", re.I)
_RE_HM = re.compile(r"(\d{1,2})[:：](\d{2})")
_RE_DAYWORD = re.compile(r"(今天|今日|昨天|昨日|前天)")
_UNIT_SEC = {"分钟": 60, "小时": 3600, "天": 86400, "周": 7 * 86400,
             "个月": 30 * 86400, "月": 30 * 86400, "年": 365 * 86400}
_EN_UNIT = {"minute": "分钟", "min": "分钟", "hour": "小时", "hr": "小时",
            "day": "天", "week": "周", "month": "个月", "year": "年"}


def _now():
    return datetime.datetime.now().replace(second=0, microsecond=0)


def _strip_span(s, span):
    """把说明里命中的时间片段抠掉（连同两侧的标点），剩下的当正文展示。"""
    a, b = span
    core = s[:a] + " " + s[b:]
    core = re.sub(r"^[\s,，、·\-—|:：]+|[\s,，、·\-—|:：]+$", "", core)
    return re.sub(r"\s{2,}", " ", core).strip()


def _span_with_hm(s, span):
    """日期后面紧跟的 HH:MM 也算时间节点的一部分，否则会残留在说明里变成「14:30 发布」。"""
    a, b = span
    tail = s[b:b + 8]
    m = _RE_HM.search(tail)
    if m and not re.search(r"[^\s,，、·\-—|]", tail[:m.start()]):   # 中间只允许分隔符
        return (a, b + m.end())
    return span


def _parse_time_node(text, base=None):
    """从链接说明里认时间节点 → ("YYYY-MM-DD HH:MM", 去时间后的说明)。
    认这些写法：2026-10-20 / 2026年10月20日 / 10月20日 / 昨天 14:30 / 3 天前 /
    2 hours ago / 刚刚。**认不出来就返回空串，不猜。**
    """
    if not text:
        return "", ""
    s = str(text)
    now = base or _now()

    def hm(dh=0, dm=0):
        m = _RE_HM.search(s)
        if m:
            h, mi = int(m.group(1)), int(m.group(2))
            if 0 <= h < 24 and 0 <= mi < 60:
                return h, mi
        return dh, dm

    for rx in (_RE_ABS_DASH, _RE_ABS_CN):
        m = rx.search(s)
        if m:
            h, mi = hm()
            try:
                dt = datetime.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), h, mi)
            except ValueError:
                return "", s
            return dt.strftime("%Y-%m-%d %H:%M"), _strip_span(s, _span_with_hm(s, m.span()))

    m = _RE_MD.search(s)
    if m:
        mo, dd = int(m.group(1)), int(m.group(2))
        h, mi = hm()
        try:
            dt = datetime.datetime(now.year, mo, dd, h, mi)
            if dt > now:                       # 没写年份又比今天晚 → 算去年的
                dt = datetime.datetime(now.year - 1, mo, dd, h, mi)
        except ValueError:
            return "", s
        return dt.strftime("%Y-%m-%d %H:%M"), _strip_span(s, _span_with_hm(s, m.span()))

    m = _RE_CN_AGO.search(s) or _RE_EN_AGO.search(s)
    if m:
        unit = m.group(2)
        key = unit if unit in _UNIT_SEC else _EN_UNIT.get(unit.lower().rstrip("s"), "天")
        dt = now - datetime.timedelta(seconds=int(m.group(1)) * _UNIT_SEC.get(key, 86400))
        return dt.strftime("%Y-%m-%d %H:%M"), _strip_span(s, m.span())

    m = re.search(r"刚刚|just\s*now", s, re.I)
    if m:
        return now.strftime("%Y-%m-%d %H:%M"), _strip_span(s, m.span())

    m = _RE_DAYWORD.search(s)
    if m:
        delta = {"今天": 0, "今日": 0, "昨天": 1, "昨日": 1, "前天": 2}[m.group(1)]
        h, mi = hm()
        dt = (now - datetime.timedelta(days=delta)).replace(hour=h, minute=mi)
        return dt.strftime("%Y-%m-%d %H:%M"), _strip_span(s, _span_with_hm(s, m.span()))

    return "", s


def _rel_label(at):
    """绝对时间 → 相对文案（刚刚 / 2 小时前 / 昨天 / 3 天前 / 10-20 / 2026-03-05）。"""
    if not at:
        return ""
    try:
        dt = datetime.datetime.strptime(at[:16], "%Y-%m-%d %H:%M")
    except ValueError:
        return at
    now = _now()
    mins = (now - dt).total_seconds() / 60
    if mins < -1:                              # 未来时间：直接给日期，不说「-3 小时前」
        return at[5:16] if dt.year == now.year else at[:16]
    if mins < 1:
        return "刚刚"
    if mins < 60:
        return f"{int(mins)} 分钟前"
    if mins < 1440:
        return f"{int(mins // 60)} 小时前"
    days = int(mins // 1440)
    if days == 1:
        return "昨天"
    if days == 2:
        return "前天"
    if days < 30:
        return f"{days} 天前"
    return at[5:10] if dt.year == now.year else at[:10]


def _norm_at(text):
    """把「2026-10-20」「2026-10-20T14:30」或自然语言统一成 YYYY-MM-DD HH:MM。"""
    t = (text or "").strip().replace("T", " ")
    if not t:
        return ""
    if len(t) == 10:
        return t + " 00:00"
    if len(t) == 16:
        return t
    at, _ = _parse_time_node(t)
    return at


def _file_row(r):
    d = dict(r)
    kind = d.get("kind") or "link"
    d["kind"] = kind
    url = d.get("url") or ""
    d["url"] = url
    note = d.get("note") or ""
    parsed, clean = _parse_time_node(note)
    at = (d.get("at") or "").strip() or parsed
    d["at"] = at
    d["at_label"] = _rel_label(at)
    d["host"] = re.sub(r"^www\.", "", urlparse(url).netloc or "") if kind == "link" else ""
    title = (d.get("title") or "").strip()
    if kind == "link":
        if not title and clean:                 # 没填标题就拿说明当标题（changelog 那种一行句子）
            title, clean = clean[:160], ""
        d["title"] = title or d["host"] or url
    else:
        d["title"] = title or "图片"
    d["note_text"] = clean                       # 说明里去掉时间片段后的正文
    d["sub"] = clean or (d["host"] if kind == "link" and d["title"] != d["host"] else "")
    return d


# 附件可以挂在哪些对象上（key → 实际表名）。新增可挂载对象只改这里 + bootstrap 里 attach 一行。
OWNER_TABLES = {
    "task": "tasks",
    "goal": "goals",
    "goal_kr": "goal_krs",
    "plan": "plans",
    "plan_kr": "plan_okrs",
    "plan_quarter": "plan_quarters",
    "note": "notes",
    "daily": "dailies",
    "trip": "trips",
    "trip_item": "trip_items",
}


def _group_files(rows):
    """把同一 owner 的附件分好组：有时间的链接（时间轴）/ 无时间的链接 / 图片。"""
    links = [f for f in rows if f["kind"] == "link"]
    timed = sorted([f for f in links if f["at"]], key=lambda f: (f["at"], f["id"]), reverse=True)
    imgs = [f for f in rows if f["kind"] == "image"]
    return {
        "links": links,
        "links_timed": timed,
        "links_plain": [f for f in links if not f["at"]],
        "images": imgs,
        "file_n": len(links),
        "img_n": len(imgs),
    }


EMPTY_FILES = {"links": [], "links_timed": [], "links_plain": [], "images": [],
               "file_n": 0, "img_n": 0}


def _files_of(conn, otype, oid):
    rows = [_file_row(r) for r in conn.execute(
        "SELECT * FROM files WHERE owner_type=? AND owner_id=? ORDER BY sort_order, id",
        (otype, oid))]
    return _group_files(rows)


def _files_index(conn):
    """bootstrap 一次查全量再按 owner 分组，避免每个对象都开一次查询。"""
    bucket = {}
    for r in conn.execute("SELECT * FROM files ORDER BY sort_order, id"):
        bucket.setdefault((r["owner_type"], r["owner_id"]), []).append(_file_row(r))
    return {k: _group_files(v) for k, v in bucket.items()}


def _file_cleanup(kind, url):
    """删记录时顺带把落盘的图片删掉（只删 /uploads/ 下的，绝不越界）。"""
    if kind != "image" or not url.startswith("/uploads/"):
        return
    name = os.path.basename(url)
    path = os.path.join(UPLOAD_DIR, name)
    try:
        if os.path.isfile(path) and os.path.abspath(path).startswith(os.path.abspath(UPLOAD_DIR)):
            os.remove(path)
    except OSError:
        pass


def _owner_exists(conn, otype, oid):
    table = OWNER_TABLES.get(otype or "")
    if not table:
        return False
    return bool(conn.execute(f"SELECT 1 FROM {table} WHERE id=?", (oid,)).fetchone())


def _task_exists(conn, tid):
    return bool(conn.execute("SELECT 1 FROM tasks WHERE id=?", (tid,)).fetchone())


def _purge_orphan_files(conn):
    """owner 被删掉后，清掉它留下的参考记录与落盘图片（库没开外键，必须显式清）。"""
    for r in conn.execute("SELECT id, owner_type, owner_id, kind, url FROM files").fetchall():
        if not _owner_exists(conn, r["owner_type"], r["owner_id"]):
            _file_cleanup(r["kind"], r["url"] or "")
            conn.execute("DELETE FROM files WHERE id=?", (r["id"],))


# ---------------------------------------------------------------- 笔记（备忘录）
def _note_row(r):
    """笔记行 → 前端可直接渲染的结构（标题/摘要/时间文案都在后端算好）。"""
    d = dict(r)
    d["pinned"] = bool(d["pinned"])
    content = d.get("content") or ""
    lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
    d["display_title"] = (d.get("title") or "").strip() or (lines[0][:40] if lines else "新笔记")
    d["preview"] = (lines[1][:60] if len(lines) > 1 else ("" if lines else "暂无内容"))
    d["chars"] = len(content)
    d["has_ai"] = bool((d.get("ai_result") or "").strip())
    d["time_label"] = _time_label(d.get("updated_at") or "")
    return d


def _time_label(ts):
    """更新时间文案：今天显示 HH:MM，今年显示 MM-DD，更早显示 YYYY-MM-DD。"""
    if not ts or len(ts) < 10:
        return ""
    date_part = ts[:10]
    today = _today()
    if date_part == today:
        return ts[11:16]
    if date_part[:4] == today[:4]:
        return date_part[5:]
    return date_part


def _notes(conn):
    return [_note_row(r) for r in conn.execute(
        "SELECT * FROM notes ORDER BY pinned DESC, updated_at DESC, id DESC")]


# ---------------------------------------------------------------- 聚合入口
@bp.route("/bootstrap")
def bootstrap():
    """一次拉取全部页面数据（前端零拼装）。"""
    today = _today()
    with get_db() as conn:
        files = _files_index(conn)          # 全量附件按 (owner_type, owner_id) 分好组
        tasks = []
        for r in conn.execute(
                "SELECT * FROM tasks WHERE parent_type='' ORDER BY done ASC, due='' ASC, due ASC, id DESC"):
            tasks.append(_task_node(conn, r, today, files))
        goals = []
        for g in conn.execute(
                "SELECT * FROM goals WHERE parent_id=0 ORDER BY done ASC, expect_date='', id DESC"):
            gd = dict(g)
            gd["done"] = bool(gd["done"])
            gd["children"] = [_task_row(r, today) for r in conn.execute(
                "SELECT * FROM tasks WHERE parent_type='goal' AND parent_id=? ORDER BY done, " + _PRI_ORDER + ", id",
                (g["id"],))]
            gd["child_total"] = len(gd["children"])
            gd["child_done"] = sum(1 for c in gd["children"] if c["done"])
            gd["subgoals"] = []
            krs = _goal_krs(conn, g["id"], today)
            gd["krs"] = krs
            gd["kr_total"] = len(krs)
            gd["kr_done"] = sum(1 for k in krs if k["done"])
            gd["progress"] = _goal_progress(gd, krs)
            gd["next_kr"] = next((k["title"] for k in krs if not k["done"]), "")
            gd["days_left"] = _days_left(gd.get("expect_date"), today)
            gd["due_text"] = _due_text(gd.get("expect_date"), today)
            gd["overdue"] = bool(gd["days_left"] is not None and gd["days_left"] < 0 and not gd["done"])
            for k in krs:
                k.update(files.get(("goal_kr", k["id"]), EMPTY_FILES))
            gd.update(files.get(("goal", g["id"]), EMPTY_FILES))
            goals.append(gd)
        plans = []
        for r in conn.execute("SELECT * FROM plans ORDER BY id"):
            pd = dict(r)
            krs = _plan_krs(conn, pd["id"], today)
            quarters = _quarters(conn, pd["id"])
            pd["krs"] = krs
            pd["quarters"] = quarters
            pd["groups"] = _plan_groups(krs)
            # 总进度回落链：KR 加权平均 → 季度平均 → 计划自身手填的值
            avg = _avg_progress(krs)
            pd["auto_src"] = "kr" if avg is not None else ""
            if avg is None and quarters:
                avg = _avg_progress(quarters)
                pd["auto_src"] = "quarter"
            pd["auto"] = avg is not None
            if avg is not None:
                pd["progress"] = avg
            for k in krs:
                k.update(files.get(("plan_kr", k["id"]), EMPTY_FILES))
            for q in quarters:
                q.update(files.get(("plan_quarter", q["id"]), EMPTY_FILES))
            pd.update(files.get(("plan", pd["id"]), EMPTY_FILES))
            plans.append(pd)
        dailies = []
        for r in conn.execute("""
                SELECT d.*, COALESCE(l.done, 0) AS today_done
                FROM dailies d
                LEFT JOIN daily_logs l ON l.daily_id = d.id AND l.log_date = :t
                ORDER BY d.sort_order, d.id
            """, {"t": today}):
            dd = dict(r)
            dd["today_done"] = bool(dd["today_done"])
            dd["streak"] = _streak(conn, dd["id"])
            dd.update(files.get(("daily", dd["id"]), EMPTY_FILES))
            dailies.append(dd)
        notes = _notes(conn)
        for n in notes:
            n.update(files.get(("note", n["id"]), EMPTY_FILES))
        return jsonify({
            "ok": True, "today": today,
            "stats": _stats(conn),
            "groups": _groups(conn),
            "tasks": tasks, "goals": goals, "plans": plans, "dailies": dailies,
            "daily_done_today": sum(1 for d in dailies if d["today_done"]),
            "notes": notes,
            # 旅游只给摘要：明细（每天/条目/预算/清单）走 GET /trips/<id>，不然一次全返回会越来越慢
            "trips": _trips_summary(conn, today, files),
            "ai": _ai_status(),
        })


# ---------------------------------------------------------------- 任务
def _task_body(body, row=None):
    """校验并合并任务字段；row 提供时表示编辑（缺省沿用旧值）。"""
    out = {}
    title = (body.get("title") if "title" in body else (row["title"] if row else "") or "")
    title = (title or "").strip()
    if row is None or "title" in body:
        if not title:
            return None, "标题不能为空"
        if len(title) > 200:
            return None, "标题过长"
    out["title"] = title
    grp = (body.get("grp") if "grp" in body else (row["grp"] if row else "")) or ""
    out["grp"] = grp.strip() or "默认"
    prio = (body.get("priority") if "priority" in body else (row["priority"] if row else "")) or "mid"
    if prio not in PRIORITIES:
        prio = (row["priority"] if row else "mid") or "mid"
    out["priority"] = prio
    due = (body.get("due") if "due" in body else (row["due"] if row else "")) or ""
    due = str(due).strip()[:10]
    out["due"] = due
    note = (body.get("note") if "note" in body else (row["note"] if row else "")) or ""
    out["note"] = str(note).strip()[:500]
    # 所属行程（旅游 tab）：0 = 不挂行程
    raw_trip = body.get("trip_id") if "trip_id" in body else (row["trip_id"] if row else 0)
    try:
        out["trip_id"] = max(0, int(raw_trip or 0))
    except (TypeError, ValueError):
        out["trip_id"] = int(row["trip_id"]) if row else 0
    out["repeat_rule"] = _dump_rule(_rule_from_body(body, row, out["due"]))
    # 定时任务置灰取消（不算逾期、不再续）：只在显式传 repeat_off 时改，其它字段的更新不会把它冲掉
    if "repeat_off" in body:
        out["repeat_off"] = 1 if body.get("repeat_off") else 0
    elif row is not None and "repeat_off" in row.keys():
        out["repeat_off"] = int(row["repeat_off"] or 0)
    else:
        out["repeat_off"] = 0
    return out, None


def _rule_from_body(body, row, due):
    """取重复规则：显式传了 repeat 就用它（null / f 为空 = 取消定时），否则沿用旧值。"""
    if "repeat" in body:
        return _norm_rule(body.get("repeat"), due)
    if row is not None:
        try:
            return _norm_rule(json.loads(row["repeat_rule"] or ""), due)
        except (KeyError, ValueError, TypeError):
            return None
    return None


@bp.route("/tasks", methods=["POST"])
def task_create():
    body = request.get_json(silent=True) or {}
    goal_id = int(body.get("goal_id") or 0)
    task_id = int(body.get("task_id") or 0)          # 挂在某个任务下 → 子任务
    data, err = _task_body(body)
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    with get_db() as conn:
        parent_type, parent_id = "", 0
        if goal_id:
            g = conn.execute("SELECT id FROM goals WHERE id=?", (goal_id,)).fetchone()
            if not g:
                return jsonify({"ok": False, "msg": "目标不存在"}), 404
            parent_type, parent_id = "goal", goal_id
        elif task_id:
            t = conn.execute("SELECT id, done FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not t:
                return jsonify({"ok": False, "msg": "父任务不存在"}), 404
            parent_type, parent_id = "task", task_id
            if t["done"]:
                # 往一个已完成的任务里新加子任务 → 父任务重新打开（否则又变成「还有没做的子任务却显示已完成」）
                conn.execute("UPDATE tasks SET done=0, updated_at=datetime('now','localtime') "
                             "WHERE id=?", (task_id,))
        cur = conn.execute(
            "INSERT INTO tasks(title,note,grp,priority,due,repeat_rule,parent_type,parent_id,trip_id) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (data["title"], data["note"], data["grp"], data["priority"], data["due"],
             data["repeat_rule"], parent_type, parent_id, data["trip_id"]))
        conn.commit()
        return jsonify({"ok": True, "id": cur.lastrowid, "msg": "已添加"})


@bp.route("/tasks/<int:tid>", methods=["PATCH"])
def task_update(tid):
    body = request.get_json(silent=True) or {}
    with get_db() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "任务不存在"}), 404
        if set(body.keys()) == {"done"}:
            info = _apply_done(conn, row, bool(body["done"]))
            conn.commit()
            return jsonify({"ok": True, "msg": "已更新", **info})
        else:
            data, err = _task_body(body, row)
            if err:
                return jsonify({"ok": False, "msg": err}), 400
            conn.execute(
                """UPDATE tasks SET title=:title, note=:note, grp=:grp, priority=:priority,
                   due=:due, repeat_rule=:repeat_rule, repeat_off=:repeat_off, trip_id=:trip_id,
                   updated_at=datetime('now','localtime') WHERE id=:id""",
                {**data, "id": tid})
            conn.commit()
            return jsonify({"ok": True, "msg": "已更新"})


@bp.route("/tasks/<int:tid>/progress", methods=["POST"])
def task_progress(tid):
    """手填任务进度；progress=null 表示清掉手填值、回到按子任务自动算。"""
    body = request.get_json(silent=True) or {}
    val = body.get("progress", None)
    with get_db() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "任务不存在"}), 404
        if val is None or val == "":
            conn.execute("""UPDATE tasks SET progress_manual=NULL,
                            updated_at=datetime('now','localtime') WHERE id=?""", (tid,))
            conn.commit()
            return jsonify({"ok": True, "msg": "已恢复自动进度", "manual": None})
        try:
            v = int(round(float(val)))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "msg": "进度必须是 0-100 的数字"}), 400
        v = max(0, min(100, v))
        msg = f"已设为 {v}%"
        if v < 100 and row["done"]:
            # 把已勾完成的任务拖到 100 以下 = 想改成「做了多少」，顺手取消勾选
            # （定时任务走 _apply_done 才会把刚续出的下一条收回）
            _apply_done(conn, row, False)
            msg = f"已设为 {v}%，并取消完成"
        conn.execute("""UPDATE tasks SET progress_manual=?,
                        updated_at=datetime('now','localtime') WHERE id=?""", (v, tid))
        conn.commit()
        return jsonify({"ok": True, "msg": msg, "manual": v})


def _sync_node_done(conn, pid):
    """按「子任务是否全完成」重算某条任务自己的 done，并一路往上同步（父 → 祖父 …）。
       · 子任务**全完成** → 父任务自动置 done=1（不然会出现「子任务 7/7 都绿了，父任务还挂着 已逾期」）；
       · 有子任务被重新打开 / 被拖走 → 父任务跟着回到未完成。
    只改 done 这一位，不走 _spawn_next（带子任务的任务不是定时任务）。
    某层父任务算出来没变化就停 —— 更上层自然也不会变。"""
    cur = pid
    for _ in range(16):                       # 层级兜底，别被脏数据带进死循环
        p = conn.execute("SELECT id, done, parent_type, parent_id FROM tasks WHERE id=?",
                         (cur,)).fetchone()
        if not p:
            return
        s = conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(done),0) d FROM tasks "
            "WHERE parent_type='task' AND parent_id=?", (cur,)).fetchone()
        if not (s["n"] or 0):
            return
        want = 1 if (s["d"] or 0) == s["n"] else 0
        if bool(p["done"]) == bool(want):
            return
        conn.execute("UPDATE tasks SET done=?, updated_at=datetime('now','localtime') WHERE id=?",
                     (want, cur))
        if p["parent_type"] != "task" or not p["parent_id"]:
            return
        cur = p["parent_id"]


def _sync_parent_done(conn, tid):
    """子任务勾选变化后，从它当前的父任务开始往上同步。"""
    r = conn.execute("SELECT parent_type, parent_id FROM tasks WHERE id=?", (tid,)).fetchone()
    if not r or r["parent_type"] != "task" or not r["parent_id"]:
        return
    _sync_node_done(conn, r["parent_id"])


def _apply_done(conn, row, done):
    """勾选 / 取消勾选：定时任务完成时续出下一次，取消勾选则把刚续出的那条收回。
    顺带往上同步父任务（子任务全完成 → 父任务自动完成，见 _sync_parent_done）。"""
    tid = row["id"]
    conn.execute("UPDATE tasks SET done=?, updated_at=datetime('now','localtime') WHERE id=?",
                 (1 if done else 0, tid))
    _sync_parent_done(conn, tid)
    if done and not row["done"]:
        nxt = _spawn_next(conn, row)
        return {"done": True, "next": nxt}
    if not done and row["done"]:
        cur = conn.execute("DELETE FROM tasks WHERE repeat_from=? AND done=0", (tid,))
        return {"done": False, "reverted": cur.rowcount}
    return {"done": bool(done)}


def _spawn_next(conn, row):
    """按规则生成下一条未完成任务；返回 {"id","due","label"} 或 None（非定时 / 已续过 / 系列结束 / 已置灰取消）。"""
    rule = _parse_rule(row["repeat_rule"] if "repeat_rule" in row.keys() else "")
    if not rule:
        return None
    if "repeat_off" in row.keys() and row["repeat_off"]:
        return None                                    # 这一条被置灰取消，不再往下续
    if conn.execute("SELECT 1 FROM tasks WHERE repeat_from=? LIMIT 1", (row["id"],)).fetchone():
        return None                                    # 同一条只续一次，重复点勾不会造副本
    due = _next_due(rule, row["due"])
    if not due:
        return None                                    # 越过结束日期
    cur = conn.execute(
        """INSERT INTO tasks(title,note,grp,priority,due,repeat_rule,repeat_from,parent_type,parent_id)
           VALUES(?,?,?,?,?,?,?,'',0)""",
        (row["title"], row["note"], row["grp"], row["priority"], due,
         _dump_rule(rule), row["id"]))
    return {"id": cur.lastrowid, "due": due, "label": _repeat_label(rule, due)}


@bp.route("/tasks/<int:tid>/toggle", methods=["POST"])
def task_toggle(tid):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "任务不存在"}), 404
        info = _apply_done(conn, row, not row["done"])
        conn.commit()
        return jsonify({"ok": True, **info})


@bp.route("/tasks/<int:tid>/complete", methods=["POST"])
def task_complete(tid):
    """**幂等**标记完成 —— 飞书卡片上的「完成」按钮用它，不能用 toggle。

    toggle 是「反着来」，对按钮回调是错的：卡片上那条要是已经被别的途径勾掉了，
    再点一下 toggle 反而把它取消完成。所以这里只做「完成」这一个方向，
    已经完成了就原样返回 ok。
    """
    with get_db() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "任务不存在"}), 404
        title = row["title"]
        if row["done"]:
            return jsonify({"ok": True, "done": True, "title": title, "msg": "已经是完成状态"})
        info = _apply_done(conn, row, True)
        conn.commit()
        return jsonify({"ok": True, "title": title, "msg": "已完成", **info})


@bp.route("/tasks/<int:tid>/notify", methods=["POST"])
def task_notify(tid):
    """点亮 / 熄灭单条任务的 🔔。

    点亮 = 这条任务到期时（走通知中枢 → 飞书）**单独**推一张卡给你，
    而不是混在「今日待办」那张汇总卡里。

    点亮的瞬间顺手发一张「已开启」的卡：不然用户点了铃铛什么都看不到，
    只能等几天后到期才知道到底通没通。发卡是**同步**的 —— 成没成当场告诉他，
    失败就说失败，不先说「已推送」再悄悄丢掉。
    """
    body = request.get_json(silent=True) or {}
    want = body.get("on")
    if want is None:                       # 不带 on 就是「反过来」
        want = None
    with get_db() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "任务不存在"}), 404
        cur = (not bool(row["notify"])) if want is None else bool(want)
        conn.execute("UPDATE tasks SET notify=?, updated_at=datetime('now','localtime') WHERE id=?",
                     (1 if cur else 0, tid))
        if not cur:
            conn.commit()
            return jsonify({"ok": True, "notify": False, "msg": "已关闭这条的提醒"})
        # 已经到期/逾期的：这张「已开启」的卡本身就是提醒，当天别再推一遍
        today = _today()
        due = (row["due"] or "")[:10]
        sent_today = bool(due) and due <= today
        if sent_today:
            conn.execute("UPDATE tasks SET notify_sent=? WHERE id=?", (today, tid))
        conn.commit()
        task = dict(row)
        task["notify"] = True
        task["due"] = due

    # 发卡放在事务外：飞书是网络调用，不能占着 sqlite 写锁
    pushed, detail = _push_task_card(task, "on")
    return jsonify({"ok": True, "notify": True, "pushed": pushed,
                    "msg": ("已开启提醒 · %s" % detail) if pushed
                           else ("提醒已开启，但推送失败：%s" % detail)})


def _push_task_card(task, kind):
    """把一条任务做成卡片发给通知中枢（同步）。返回 (ok, 说明)。

    走的是中枢的 /api/notify/send —— 同步直发，不排队、不被免打扰攒到明早，
    因为这是**用户当场点的按钮**，点了就要立刻看到结果。
    """
    try:
        from todo_notify import push_task_card
    except Exception as exc:                                     # noqa: BLE001
        return False, "通知模块不可用（%s）" % type(exc).__name__
    try:
        return push_task_card(task, kind)
    except Exception as exc:                                     # noqa: BLE001
        return False, "%s: %s" % (type(exc).__name__, exc)


@bp.route("/tasks/<int:tid>/move", methods=["POST"])
def task_move(tid):
    """拖拽迁移：把一条任务挂到另一条任务下面（parent_id=0 表示移回顶层）。
    支持任意层级，但必须挡住「挂到自己的后代上」——那会造出一个环，整棵子树从此取不出来。"""
    body = request.get_json(silent=True) or {}
    try:
        parent_id = int(body.get("parent_id") or 0)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "msg": "parent_id 不合法"}), 400
    with get_db() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "任务不存在"}), 404
        if parent_id == tid:
            return jsonify({"ok": False, "msg": "不能挂到自己身上"}), 400
        if parent_id:
            parent = conn.execute("SELECT * FROM tasks WHERE id=?", (parent_id,)).fetchone()
            if not parent:
                return jsonify({"ok": False, "msg": "目标父任务不存在"}), 404
            # 沿着目标的祖先链往上走，撞到自己就是环
            cur, hops = parent, 0
            while cur is not None and hops < 200:
                if cur["id"] == tid:
                    return jsonify({"ok": False, "msg": "不能挂到自己的子任务下面"}), 400
                if cur["parent_type"] == "task" and cur["parent_id"]:
                    cur = conn.execute("SELECT * FROM tasks WHERE id=?", (cur["parent_id"],)).fetchone()
                else:
                    cur = None
                hops += 1
            conn.execute(
                "UPDATE tasks SET parent_type='task', parent_id=?, "
                "updated_at=datetime('now','localtime') WHERE id=?", (parent_id, tid))
        else:
            conn.execute(
                "UPDATE tasks SET parent_type='', parent_id=0, "
                "updated_at=datetime('now','localtime') WHERE id=?", (tid,))
        # 换爹之后两边都要重算：新父任务可能因它加入而不能再算完成，老父任务可能剩下的都做完了
        old_pid = row["parent_id"] if row["parent_type"] == "task" else 0
        _sync_parent_done(conn, tid)
        if old_pid and old_pid != parent_id:
            _sync_node_done(conn, old_pid)
        # 拖走的任务不再受目标/父任务的分组约束？分组字段保留，免得用户看到分组莫名变了
        conn.commit()
        return jsonify({"ok": True, "msg": "已移回顶层" if not parent_id else "已变成子任务"})


@bp.route("/repeat/preview", methods=["POST"])
def repeat_preview():
    """弹窗里选完频率即时回显「下次哪天」——算法只留后端一份，前端不重复实现。"""
    body = request.get_json(silent=True) or {}
    due = str(body.get("due") or "").strip()[:10]
    rule = _norm_rule(body.get("repeat"), due)
    if not rule:
        return jsonify({"ok": True, "label": "", "next": ""})
    return jsonify({"ok": True, "label": _repeat_label(rule, due),
                    "next": _next_due(rule, due)})


@bp.route("/tasks/<int:tid>", methods=["DELETE"])
def task_delete(tid):
    with get_db() as conn:
        row = conn.execute("SELECT parent_type, parent_id FROM tasks WHERE id=?", (tid,)).fetchone()
        conn.execute("""WITH RECURSIVE sub(id) AS (
                            SELECT id FROM tasks WHERE parent_type='task' AND parent_id=:id
                            UNION ALL
                            SELECT t.id FROM tasks t JOIN sub ON t.parent_type='task' AND t.parent_id=sub.id
                        )
                        DELETE FROM tasks WHERE id IN (SELECT id FROM sub)""", {"id": tid})
        conn.execute("DELETE FROM tasks WHERE id=?", (tid,))
        # 删掉的是父任务最后一个没做完的子任务 → 父任务顺手置完成
        if row and row["parent_type"] == "task" and row["parent_id"]:
            _sync_node_done(conn, row["parent_id"])
        _purge_orphan_files(conn)
        conn.commit()
        return jsonify({"ok": True, "msg": "已删除"})


@bp.route("/tasks/clear-done", methods=["POST"])
def task_clear_done():
    with get_db() as conn:
        # 连同「已完成任务」下面的整棵子任务树一起清掉，避免留下找不到父任务的孤儿行
        conn.execute("""WITH RECURSIVE sub(id) AS (
                            SELECT id FROM tasks WHERE parent_type='task'
                              AND parent_id IN (SELECT id FROM tasks WHERE done=1)
                            UNION ALL
                            SELECT t.id FROM tasks t JOIN sub ON t.parent_type='task' AND t.parent_id=sub.id
                        )
                        DELETE FROM tasks WHERE id IN (SELECT id FROM sub)""")
        cur = conn.execute("DELETE FROM tasks WHERE done=1")
        _purge_orphan_files(conn)
        conn.commit()
        return jsonify({"ok": True, "msg": f"已清理 {cur.rowcount} 条已完成任务"})


# ---------------------------------------------------------------- 参考链接 / 图片（可挂任意对象）
@bp.route("/time/preview", methods=["POST"])
def time_preview():
    """给前端输入框做即时回显：这段说明会不会被识别成时间轴条目。
    解析只在这里和后端写入时各跑一次，前端不再维护第二套正则。"""
    body = request.get_json(silent=True) or {}
    text = (body.get("text") or "").strip()
    at, clean = _parse_time_node(text)
    at = _norm_at(body.get("at") or "") or at
    return jsonify({"ok": True, "axis": bool(at), "at": at,
                    "at_label": _rel_label(at), "note_text": clean})


def _owner_or_404(conn, otype, oid):
    if otype not in OWNER_TABLES:
        return jsonify({"ok": False, "msg": f"不支持的挂载对象：{otype}"}), 400
    if not _owner_exists(conn, otype, oid):
        return jsonify({"ok": False, "msg": "要挂载的对象不存在"}), 404
    return None


@bp.route("/files/<otype>/<int:oid>/links", methods=["POST"])
def link_add(otype, oid):
    """加一条参考链接。说明里带时间节点（"2 小时前"/"10月20日"）会自动解析成时间轴条目。"""
    body = request.get_json(silent=True) or {}
    url = (body.get("url") or "").strip()
    if not url:
        return jsonify({"ok": False, "msg": "链接不能为空"}), 400
    if not re.match(r"^[a-zA-Z][\w+.-]*://", url):
        url = "https://" + url
    note = (body.get("note") or "").strip()[:500]
    title = (body.get("title") or "").strip()[:200]
    at = _norm_at(body.get("at") or "") or _parse_time_node(note)[0]
    with get_db() as conn:
        bad = _owner_or_404(conn, otype, oid)
        if bad:
            return bad
        conn.execute(
            "INSERT INTO files (owner_type, owner_id, kind, url, title, note, at) "
            "VALUES (?,?,?,?,?,?,?)",
            (otype, oid, "link", url, title, note, at))
        conn.commit()
        return jsonify({"ok": True, **_files_of(conn, otype, oid)})


@bp.route("/files/<int:fid>", methods=["PATCH"])
def file_update(fid):
    body = request.get_json(silent=True) or {}
    with get_db() as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "这条参考不存在"}), 404
        note = (body.get("note") if "note" in body else row["note"]) or ""
        title = (body.get("title") if "title" in body else row["title"]) or ""
        if "at" in body:
            at = _norm_at(body.get("at"))
        else:                                   # 改了说明就重解析时间节点
            at, _ = _parse_time_node(note)
        conn.execute("UPDATE files SET title=?, note=?, at=? WHERE id=?",
                     (title.strip()[:200], note.strip()[:500], at, fid))
        conn.commit()
        return jsonify({"ok": True, **_files_of(conn, row["owner_type"], row["owner_id"])})


@bp.route("/files/<int:fid>", methods=["DELETE"])
def file_delete(fid):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "这条参考不存在"}), 404
        conn.execute("DELETE FROM files WHERE id=?", (fid,))
        conn.commit()
        _file_cleanup(row["kind"], row["url"] or "")
        return jsonify({"ok": True, **_files_of(conn, row["owner_type"], row["owner_id"])})


@bp.route("/files/<otype>/<int:oid>/images", methods=["POST"])
def image_add(otype, oid):
    """上传图片（截图/参考图）。字段名固定 file，前端拖拽、粘贴、选文件都走这里。"""
    f = request.files.get("file")
    if f is None or not f.filename:
        return jsonify({"ok": False, "msg": "没收到图片"}), 400
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in IMG_EXTS:
        ext = ".png"                            # 粘贴来的 blob 常常没有扩展名
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    stamp = datetime.date.today().strftime("%Y%m%d")
    name = f"{otype}{oid}_{stamp}_{uuid.uuid4().hex[:8]}{ext}"
    path = os.path.join(UPLOAD_DIR, name)
    f.save(path)
    size = os.path.getsize(path)
    if size > IMG_MAX:
        os.remove(path)
        return jsonify({"ok": False, "msg": "图片太大（上限 12MB）"}), 400
    note = (request.form.get("note") or "").strip()[:500]
    at = _norm_at(request.form.get("at") or "") or _parse_time_node(note)[0]
    with get_db() as conn:
        bad = _owner_or_404(conn, otype, oid)
        if bad:
            _file_cleanup("image", "/uploads/" + name)
            return bad
        conn.execute(
            "INSERT INTO files (owner_type, owner_id, kind, url, title, note, at, size) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (otype, oid, "image", f"/uploads/{name}",
             (request.form.get("title") or "").strip()[:200], note, at, size))
        conn.commit()
        return jsonify({"ok": True, **_files_of(conn, otype, oid)})


# 旧路径保留（任务）——缓存里的旧前端可能还在打，转调同一套逻辑
@bp.route("/tasks/<int:tid>/links", methods=["POST"])
def task_link_add(tid):
    return link_add("task", tid)


@bp.route("/tasks/<int:tid>/images", methods=["POST"])
def task_image_add(tid):
    return image_add("task", tid)


@bp.route("/uploads/<path:name>")
def uploads(name):
    return send_from_directory(UPLOAD_DIR, name, max_age=86400)


# ---------------------------------------------------------------- 飞书通知
@bp.route("/notify-test", methods=["POST"])
def notify_test():
    """手动推一张「今日待办」卡（force 直接发，不等每日定时、不被免打扰攒住）。

    用途：配置完通知后先看看效果。卡片内容是当前真实的逾期/今日到期数据，
    没有任何待办时也照发（显示「今天没有到期任务」），方便确认链路是通的。
    """
    from todo_notify import build_payload, collect, emit
    today = _today()
    snap = collect(today)
    if not (snap.get("overdue") or snap.get("today_due") or snap.get("high")):
        snap["empty_demo"] = True          # 卡片模板见到就显示「没有到期任务」
    # dedup 用时间戳：连点两次测试按钮也应该各发一张
    payload = build_payload(today, snap, dedup_date="test:" + datetime.datetime.now().strftime("%H%M%S"))
    payload["force"] = True
    try:
        ok, msg = emit(payload)
    except Exception as e:
        return jsonify({"ok": False, "msg": f"通知中枢没运行？({type(e).__name__})"}), 502
    return jsonify({"ok": ok, "msg": msg or ("已推送" if ok else "中枢拒绝")}), (200 if ok else 502)


# ---------------------------------------------------------------- OKR（目标 KR / 计划 KR）
# 口径：KR 是一个 0-100 的进度，不再只有「做完 / 没做」。父级进度 = 各 KR 按权重加权平均，
# 没有 KR 时才回落到老口径（目标的关联任务完成率、计划的手拖总进度），保证历史数据不跳变。
def _pct(v, fallback=0):
    try:
        return max(0, min(100, int(round(float(v)))))
    except (TypeError, ValueError):
        return fallback


def _weight(v):
    try:
        return max(1, min(9, int(v)))
    except (TypeError, ValueError):
        return 1


def _days_left(date_str, today):
    d, t = _as_date(date_str), _as_date(today)
    return None if (not d or not t) else (d - t).days


def _due_text(date_str, today):
    """目标期望日期的说法：超期/今天/剩 N 天。"""
    n = _days_left(date_str, today)
    if n is None:
        return ""
    if n < 0:
        return "超期 %d 天" % (-n)
    if n == 0:
        return "今天到期"
    return "剩 %d 天" % n


def _kr_view(r, today, plan=False):
    d = dict(r)
    d["progress"] = _pct(d.get("progress"))
    d["done"] = d["progress"] >= 100
    d["weight"] = _weight(d.get("weight"))
    d["due"] = (d.get("due") or "")[:10]
    d["due_label"] = _due_label(d["due"], today) if d["due"] else ""
    d["overdue"] = bool(d["due"] and not d["done"] and d["due"] < today)
    if plan:
        d["objective"] = (d.get("objective") or "").strip()
        d["title"] = (d.get("key_result") or "").strip()
        d.pop("key_result", None)
    else:
        d["title"] = (d.get("title") or "").strip()
    return d


def _goal_krs(conn, gid, today):
    return [_kr_view(r, today) for r in conn.execute(
        "SELECT * FROM goal_krs WHERE goal_id=? ORDER BY sort_order, id", (gid,))]


def _plan_krs(conn, pid, today):
    return [_kr_view(r, today, plan=True) for r in conn.execute(
        "SELECT * FROM plan_okrs WHERE plan_id=? ORDER BY sort_order, id", (pid,))]


def _avg_progress(items):
    """按权重加权平均；没有条目返回 None（交给调用方回落老口径）。"""
    if not items:
        return None
    total_w = sum(_weight(i.get("weight")) for i in items)
    if not total_w:
        return None
    got = sum(_weight(i.get("weight")) * _pct(i.get("progress")) for i in items)
    return int(round(got / total_w))


def _plan_groups(krs):
    """计划侧按 O 分组（没有 O 的 KR 归到空标题组，UI 不显示分组头）。"""
    groups, index = [], {}
    for k in krs:
        key = k.get("objective") or ""
        if key not in index:
            index[key] = {"objective": key, "items": [], "pct": 0}
            groups.append(index[key])
        index[key]["items"].append(k)
    for g in groups:
        g["pct"] = _avg_progress(g["items"]) or 0
    return groups


def _quarters(conn, pid):
    """计划的季度拆解（plan_quarters 表：quarter 形如 "2026 Q4"，summary 是这季要做什么）。"""
    out = []
    for r in conn.execute("SELECT * FROM plan_quarters WHERE plan_id=? ORDER BY sort_order, id", (pid,)):
        d = dict(r)
        d["quarter"] = (d.get("quarter") or "").strip()
        d["summary"] = (d.get("summary") or "").strip()
        d["progress"] = _pct(d.get("progress"))
        d["done"] = d["progress"] >= 100
        out.append(d)
    return out


def _auto_quarter(conn, pid):
    """下一个还没用过的季度标签，从当前季度往后找（例：2026 Q4）。"""
    used = {r["quarter"] for r in conn.execute(
        "SELECT quarter FROM plan_quarters WHERE plan_id=?", (pid,))}
    today = datetime.date.today()
    y, q = today.year, (today.month - 1) // 3 + 1
    for _ in range(24):
        label = "%d Q%d" % (y, q)
        if label not in used:
            return label
        q += 1
        if q > 4:
            y, q = y + 1, 1
    return "%d Q%d" % (y, q)


def _goal_progress(gd, krs):
    if gd.get("done"):
        return 100
    avg = _avg_progress(krs)
    if avg is not None:
        return avg
    if gd.get("child_total"):
        return int(round(gd["child_done"] * 100 / gd["child_total"]))
    return 0


def _next_sort(conn, table, col, pid):
    row = conn.execute("SELECT MAX(sort_order) m FROM %s WHERE %s=?" % (table, col), (pid,)).fetchone()
    return (row["m"] or 0) + 1


def _kr_body(body, row=None, plan=False):
    """KR 的增改共用校验，只返回「这次要动的字段」；plan=True 时标题列名是 key_result。"""
    cur_title = ((row["key_result"] if plan else row["title"]) or "") if row is not None else ""
    if "title" in body:
        title = body.get("title")
    elif plan and "key_result" in body:
        title = body.get("key_result")
    else:
        title = cur_title
    title = str(title or "").strip()
    if not title:
        return None, "内容不能为空"
    if len(title) > 120:
        return None, "内容过长"
    out = {"title": title}
    if row is None or "progress" in body:
        out["progress"] = _pct(body.get("progress"), _pct(row["progress"]) if row else 0)
    if row is None or "due" in body:
        due = str(body.get("due") or "").strip()[:10]
        out["due"] = due if _as_date(due) else ""
    if row is None or "weight" in body:
        out["weight"] = _weight(body.get("weight", 1))
    if plan and (row is None or "objective" in body):
        raw = body.get("objective", row["objective"] if row else "")
        out["objective"] = str(raw or "").strip()[:60]
    return out, None


# ---------------------------------------------------------------- 目标
@bp.route("/goals", methods=["POST"])
def goal_create():
    body = request.get_json(silent=True) or {}
    title = (body.get("title") or "").strip()
    if not title:
        return jsonify({"ok": False, "msg": "标题不能为空"}), 400
    expect = str(body.get("expect_date") or "").strip()[:10]
    note = (body.get("note") or "").strip()[:500]
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO goals(title,note,expect_date) VALUES(?,?,?)", (title, note, expect))
        conn.commit()
        return jsonify({"ok": True, "id": cur.lastrowid, "msg": "已添加"})


@bp.route("/goals/<int:gid>", methods=["PATCH"])
def goal_update(gid):
    body = request.get_json(silent=True) or {}
    with get_db() as conn:
        row = conn.execute("SELECT * FROM goals WHERE id=?", (gid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "目标不存在"}), 404
        if set(body.keys()) == {"done"}:
            conn.execute("UPDATE goals SET done=? WHERE id=?", (1 if body["done"] else 0, gid))
        else:
            title = (body.get("title") or row["title"]).strip()
            if not title:
                return jsonify({"ok": False, "msg": "标题不能为空"}), 400
            expect = str(body.get("expect_date") if "expect_date" in body else row["expect_date"] or "").strip()[:10]
            note = (body.get("note") if "note" in body else row["note"] or "")
            conn.execute("UPDATE goals SET title=?, note=?, expect_date=? WHERE id=?",
                         (title, str(note).strip()[:500], expect, gid))
        conn.commit()
        return jsonify({"ok": True, "msg": "已更新"})


@bp.route("/goals/<int:gid>", methods=["DELETE"])
def goal_delete(gid):
    """删除目标：其子任务退回独立任务，子目标提升为顶级目标，KR 一并清掉。"""
    with get_db() as conn:
        if not conn.execute("SELECT id FROM goals WHERE id=?", (gid,)).fetchone():
            return jsonify({"ok": False, "msg": "目标不存在"}), 404
        conn.execute("UPDATE tasks SET parent_type='', parent_id=0 WHERE parent_type='goal' AND parent_id=?", (gid,))
        conn.execute("UPDATE goals SET parent_id=0 WHERE parent_id=?", (gid,))
        conn.execute("DELETE FROM goal_krs WHERE goal_id=?", (gid,))
        conn.execute("DELETE FROM goals WHERE id=?", (gid,))
        _purge_orphan_files(conn)
        conn.commit()
        return jsonify({"ok": True, "msg": "已删除（子任务已退回任务列表）"})


# ---------------------------------------------------------------- 目标 KR
@bp.route("/goals/<int:gid>/krs", methods=["POST"])
def goal_kr_create(gid):
    body = request.get_json(silent=True) or {}
    with get_db() as conn:
        if not conn.execute("SELECT id FROM goals WHERE id=?", (gid,)).fetchone():
            return jsonify({"ok": False, "msg": "目标不存在"}), 404
        data, err = _kr_body(body)
        if err:
            return jsonify({"ok": False, "msg": err}), 400
        cur = conn.execute(
            "INSERT INTO goal_krs(goal_id,title,progress,due,weight,sort_order) VALUES(?,?,?,?,?,?)",
            (gid, data["title"], data.get("progress", 0), data.get("due", ""),
             data.get("weight", 1), _next_sort(conn, "goal_krs", "goal_id", gid)))
        conn.commit()
        return jsonify({"ok": True, "id": cur.lastrowid, "msg": "已添加"})


@bp.route("/goal-krs/<int:kid>", methods=["PATCH"])
def goal_kr_update(kid):
    body = request.get_json(silent=True) or {}
    with get_db() as conn:
        row = conn.execute("SELECT * FROM goal_krs WHERE id=?", (kid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "KR 不存在"}), 404
        data, err = _kr_body(body, row)
        if err:
            return jsonify({"ok": False, "msg": err}), 400
        sets = ["title=:title"]
        if "progress" in data:
            sets.append("progress=:progress")
        if "due" in data:
            sets.append("due=:due")
        if "weight" in data:
            sets.append("weight=:weight")
        conn.execute("UPDATE goal_krs SET %s WHERE id=:id" % ", ".join(sets), {**data, "id": kid})
        conn.commit()
        return jsonify({"ok": True, "msg": "已更新"})


@bp.route("/goal-krs/<int:kid>", methods=["DELETE"])
def goal_kr_delete(kid):
    with get_db() as conn:
        conn.execute("DELETE FROM goal_krs WHERE id=?", (kid,))
        _purge_orphan_files(conn)
        conn.commit()
        return jsonify({"ok": True, "msg": "已删除"})


# ---------------------------------------------------------------- 计划
@bp.route("/plans", methods=["POST"])
def plan_create():
    body = request.get_json(silent=True) or {}
    title = (body.get("title") or "").strip()
    if not title:
        return jsonify({"ok": False, "msg": "标题不能为空"}), 400
    try:
        progress = max(0, min(100, int(body.get("progress") or 0)))
    except (TypeError, ValueError):
        progress = 0
    with get_db() as conn:
        cur = conn.execute("INSERT INTO plans(title,progress) VALUES(?,?)", (title, progress))
        conn.commit()
        return jsonify({"ok": True, "id": cur.lastrowid, "msg": "已添加"})


@bp.route("/plans/<int:pid>", methods=["PATCH"])
def plan_update(pid):
    body = request.get_json(silent=True) or {}
    with get_db() as conn:
        row = conn.execute("SELECT * FROM plans WHERE id=?", (pid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "计划不存在"}), 404
        title = (body.get("title") or row["title"]).strip()
        if not title:
            return jsonify({"ok": False, "msg": "标题不能为空"}), 400
        progress = body.get("progress", row["progress"])
        try:
            progress = max(0, min(100, int(progress)))
        except (TypeError, ValueError):
            progress = row["progress"]
        conn.execute("UPDATE plans SET title=?, progress=? WHERE id=?", (title, progress, pid))
        conn.commit()
        return jsonify({"ok": True, "msg": "已更新"})


@bp.route("/plans/<int:pid>", methods=["DELETE"])
def plan_delete(pid):
    with get_db() as conn:
        conn.execute("DELETE FROM plan_okrs WHERE plan_id=?", (pid,))
        conn.execute("DELETE FROM plan_quarters WHERE plan_id=?", (pid,))
        conn.execute("DELETE FROM plans WHERE id=?", (pid,))
        _purge_orphan_files(conn)
        conn.commit()
        return jsonify({"ok": True, "msg": "已删除"})


# ---------------------------------------------------------------- 计划 KR（按 O 分组）
@bp.route("/plans/<int:pid>/krs", methods=["POST"])
def plan_kr_create(pid):
    body = request.get_json(silent=True) or {}
    with get_db() as conn:
        if not conn.execute("SELECT id FROM plans WHERE id=?", (pid,)).fetchone():
            return jsonify({"ok": False, "msg": "计划不存在"}), 404
        data, err = _kr_body(body, plan=True)
        if err:
            return jsonify({"ok": False, "msg": err}), 400
        cur = conn.execute(
            "INSERT INTO plan_okrs(plan_id,objective,key_result,progress,due,weight,sort_order) "
            "VALUES(?,?,?,?,?,?,?)",
            (pid, data.get("objective", ""), data["title"], data.get("progress", 0),
             data.get("due", ""), data.get("weight", 1), _next_sort(conn, "plan_okrs", "plan_id", pid)))
        conn.commit()
        return jsonify({"ok": True, "id": cur.lastrowid, "msg": "已添加"})


@bp.route("/plan-krs/<int:kid>", methods=["PATCH"])
def plan_kr_update(kid):
    body = request.get_json(silent=True) or {}
    with get_db() as conn:
        row = conn.execute("SELECT * FROM plan_okrs WHERE id=?", (kid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "KR 不存在"}), 404
        data, err = _kr_body(body, row, plan=True)
        if err:
            return jsonify({"ok": False, "msg": err}), 400
        sets = ["key_result=:title"]
        if "progress" in data:
            sets.append("progress=:progress")
        if "due" in data:
            sets.append("due=:due")
        if "weight" in data:
            sets.append("weight=:weight")
        if "objective" in data:
            sets.append("objective=:objective")
        conn.execute("UPDATE plan_okrs SET %s WHERE id=:id" % ", ".join(sets), {**data, "id": kid})
        conn.commit()
        return jsonify({"ok": True, "msg": "已更新"})


@bp.route("/plan-krs/<int:kid>", methods=["DELETE"])
def plan_kr_delete(kid):
    with get_db() as conn:
        conn.execute("DELETE FROM plan_okrs WHERE id=?", (kid,))
        _purge_orphan_files(conn)
        conn.commit()
        return jsonify({"ok": True, "msg": "已删除"})


# ---------------------------------------------------------------- 计划季度拆解
@bp.route("/plans/<int:pid>/quarters", methods=["POST"])
def plan_quarter_create(pid):
    body = request.get_json(silent=True) or {}
    with get_db() as conn:
        if not conn.execute("SELECT id FROM plans WHERE id=?", (pid,)).fetchone():
            return jsonify({"ok": False, "msg": "计划不存在"}), 404
        quarter = str(body.get("quarter") or "").strip()[:16] or _auto_quarter(conn, pid)
        summary = str(body.get("summary") or "").strip()[:200]
        cur = conn.execute(
            "INSERT INTO plan_quarters(plan_id,quarter,summary,progress,sort_order) VALUES(?,?,?,?,?)",
            (pid, quarter, summary, _pct(body.get("progress")),
             _next_sort(conn, "plan_quarters", "plan_id", pid)))
        conn.commit()
        return jsonify({"ok": True, "id": cur.lastrowid, "quarter": quarter, "msg": "已添加"})


@bp.route("/plan-quarters/<int:qid>", methods=["PATCH"])
def plan_quarter_update(qid):
    body = request.get_json(silent=True) or {}
    with get_db() as conn:
        row = conn.execute("SELECT * FROM plan_quarters WHERE id=?", (qid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "季度不存在"}), 404
        quarter = str(body.get("quarter", row["quarter"]) or "").strip()[:16] or row["quarter"]
        summary = str(body.get("summary", row["summary"]) or "").strip()[:200]
        progress = _pct(body.get("progress"), row["progress"])
        conn.execute("UPDATE plan_quarters SET quarter=?, summary=?, progress=? WHERE id=?",
                     (quarter, summary, progress, qid))
        conn.commit()
        return jsonify({"ok": True, "msg": "已更新"})


@bp.route("/plan-quarters/<int:qid>", methods=["DELETE"])
def plan_quarter_delete(qid):
    with get_db() as conn:
        conn.execute("DELETE FROM plan_quarters WHERE id=?", (qid,))
        _purge_orphan_files(conn)
        conn.commit()
        return jsonify({"ok": True, "msg": "已删除"})


# ---------------------------------------------------------------- 每日打卡
@bp.route("/dailies", methods=["POST"])
def daily_create():
    body = request.get_json(silent=True) or {}
    title = (body.get("title") or "").strip()
    if not title:
        return jsonify({"ok": False, "msg": "标题不能为空"}), 400
    icon = (body.get("icon") or "").strip() or "🔁"
    with get_db() as conn:
        cur = conn.execute("INSERT INTO dailies(title,note,icon) VALUES(?,?,?)",
                           (title, (body.get("note") or "").strip()[:500], icon))
        conn.commit()
        return jsonify({"ok": True, "id": cur.lastrowid, "msg": "已添加"})


@bp.route("/dailies/<int:did>", methods=["PATCH"])
def daily_update(did):
    body = request.get_json(silent=True) or {}
    with get_db() as conn:
        row = conn.execute("SELECT * FROM dailies WHERE id=?", (did,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "打卡项不存在"}), 404
        title = (body.get("title") or row["title"]).strip()
        if not title:
            return jsonify({"ok": False, "msg": "标题不能为空"}), 400
        icon = (body.get("icon") or row["icon"] or "🔁").strip()
        enabled = 1 if body.get("enabled", row["enabled"]) else 0
        conn.execute("UPDATE dailies SET title=?, icon=?, enabled=? WHERE id=?",
                     (title, icon, enabled, did))
        conn.commit()
        return jsonify({"ok": True, "msg": "已更新"})


@bp.route("/dailies/<int:did>", methods=["DELETE"])
def daily_delete(did):
    with get_db() as conn:
        conn.execute("DELETE FROM daily_logs WHERE daily_id=?", (did,))
        conn.execute("DELETE FROM dailies WHERE id=?", (did,))
        _purge_orphan_files(conn)
        conn.commit()
        return jsonify({"ok": True, "msg": "已删除"})


@bp.route("/dailies/<int:did>/checkin", methods=["POST"])
def daily_checkin(did):
    """今日打卡 / 取消打卡（切换）。"""
    today = _today()
    with get_db() as conn:
        if not conn.execute("SELECT id FROM dailies WHERE id=?", (did,)).fetchone():
            return jsonify({"ok": False, "msg": "打卡项不存在"}), 404
        row = conn.execute("SELECT id FROM daily_logs WHERE daily_id=? AND log_date=?",
                           (did, today)).fetchone()
        if row:
            conn.execute("DELETE FROM daily_logs WHERE daily_id=? AND log_date=?", (did, today))
            done, streak = False, 0
        else:
            conn.execute("INSERT INTO daily_logs(daily_id, log_date, done) VALUES(?,?,1)", (did, today))
            done, streak = True, _streak(conn, did)
        conn.commit()
        total = conn.execute("SELECT COUNT(*) FROM dailies WHERE enabled=1").fetchone()[0]
        done_today = conn.execute(
            "SELECT COUNT(*) FROM daily_logs l JOIN dailies d ON d.id=l.daily_id "
            "WHERE d.enabled=1 AND l.log_date=? AND l.done=1", (today,)).fetchone()[0]
        return jsonify({"ok": True, "done": done, "streak": streak,
                        "total": total, "done_today": done_today})


# ---------------------------------------------------------------- 笔记接口
@bp.route("/notes", methods=["POST"])
def note_create():
    body = request.get_json(silent=True) or {}
    title = str(body.get("title") or "").strip()[:120]
    content = str(body.get("content") or "")[:NOTE_MAX]
    if not title and not content.strip():
        return jsonify({"ok": False, "msg": "笔记内容不能为空"}), 400
    with get_db() as conn:
        cur = conn.execute("INSERT INTO notes(title, content) VALUES(?,?)", (title, content))
        conn.commit()
        row = conn.execute("SELECT * FROM notes WHERE id=?", (cur.lastrowid,)).fetchone()
        return jsonify({"ok": True, "msg": "已保存", "note": _note_row(row)})


@bp.route("/notes/<int:nid>", methods=["PATCH"])
def note_update(nid):
    body = request.get_json(silent=True) or {}
    with get_db() as conn:
        row = conn.execute("SELECT * FROM notes WHERE id=?", (nid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "笔记不存在"}), 404
        if set(body.keys()) == {"pinned"}:
            conn.execute("UPDATE notes SET pinned=? WHERE id=?",
                         (1 if body["pinned"] else 0, nid))
        else:
            title = str(body.get("title") if "title" in body else row["title"] or "").strip()[:120]
            content = str(body.get("content") if "content" in body else row["content"] or "")[:NOTE_MAX]
            if not title and not content.strip():
                return jsonify({"ok": False, "msg": "笔记内容不能为空"}), 400
            conn.execute("UPDATE notes SET title=?, content=?, "
                         "updated_at=datetime('now','localtime') WHERE id=?",
                         (title, content, nid))
        conn.commit()
        row = conn.execute("SELECT * FROM notes WHERE id=?", (nid,)).fetchone()
        return jsonify({"ok": True, "msg": "已保存", "note": _note_row(row)})


@bp.route("/notes/<int:nid>", methods=["DELETE"])
def note_delete(nid):
    with get_db() as conn:
        conn.execute("DELETE FROM notes WHERE id=?", (nid,))
        _purge_orphan_files(conn)
        conn.commit()
        return jsonify({"ok": True, "msg": "已删除"})


# ---------------------------------------------------------------- AI 分析（设置里下发的渠道+模型）
def _ai_target():
    """解析本应用当前使用的 渠道+模型（每次调用实时读 llm.json）。

    优先 apps.todo（设置 → 模型配置 为待办单独分配的），否则回落 default_provider。
    返回 (provider_name, model, provider_cfg, error)。
    """
    try:
        with open(LLM_CFG, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception as e:
        return None, None, None, f"读取模型配置失败：{type(e).__name__}"
    assigned = (cfg.get("apps") or {}).get("todo") or {}
    name = assigned.get("provider") or cfg.get("default_provider")
    prov = (cfg.get("providers") or {}).get(name)
    if not prov:
        return None, None, None, "未配置可用渠道，请到「设置 → 模型配置」分配"
    model = assigned.get("model") or prov.get("model")
    if not model:
        return None, None, None, f"渠道 {name} 未指定模型"
    if not prov.get("api_key"):
        return None, None, None, f"渠道 {name} 缺少 API Key"
    return name, model, prov, None


def _ai_status():
    """前端展示用：当前 AI 渠道/模型是否就绪（不含密钥）。"""
    name, model, _, err = _ai_target()
    return {"ready": err is None, "provider": name or "", "model": model or "",
            "hint": err or f"{name} · {model}"}


def _chat(prov, model, messages):
    """OpenAI 兼容 chat/completions 调用，返回 (文本, 错误)。"""
    payload = {"model": model, "messages": messages, "temperature": 0.3}
    req = urllib.request.Request(
        prov["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + prov.get("api_key", "")},
        method="POST")
    # 默认直连；渠道配了 proxy 才走它（intern-ai 这类只放行境内 IP 的渠道需要）
    _proxy = (prov.get("proxy") or "").strip()
    opener = (urllib.request.build_opener(urllib.request.ProxyHandler(
        {"http": _proxy, "https": _proxy})) if _proxy
        else urllib.request.build_opener(urllib.request.ProxyHandler({})))
    try:
        _t0 = time.time()
        with opener.open(req, timeout=AI_TIMEOUT) as r:
            d = json.loads(r.read().decode("utf-8"))
        if _usage_record:
            _usage_record("todo", (prov.get("name") or ""), model, d, _t0, source="note")
        text = (d.get("choices") or [{}])[0].get("message", {}).get("content", "")
        return (text or "").strip(), None
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode("utf-8"))
            msg = detail.get("error", {}).get("message") or str(detail)[:200]
        except Exception:
            msg = f"HTTP {e.code}"
        return None, f"模型返回错误：{msg}"
    except Exception as e:
        return None, f"调用失败：{type(e).__name__}"


AI_PROMPTS = {
    "summary": "请阅读下面的笔记，用中文给出：1) 一句话主旨；2) 3-5 条要点；3) 需要注意的问题。",
    "todo": "请从下面的笔记中提取可执行的待办事项，用中文按「- [ ] 事项（建议优先级：高/中/低）」逐条列出，"
            "没有明确待办时说明原因。",
    "polish": "请在不改变原意的前提下，把下面的笔记整理成结构清晰、语句通顺的中文文本，保留全部关键信息。",
}


@bp.route("/notes/<int:nid>/analyze", methods=["POST"])
def note_analyze(nid):
    """对一篇笔记做 AI 分析，结果落库（前端下次打开仍能看到）。"""
    body = request.get_json(silent=True) or {}
    mode = body.get("mode") if body.get("mode") in AI_PROMPTS else "summary"
    with get_db() as conn:
        row = conn.execute("SELECT title, content FROM notes WHERE id=?", (nid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "笔记不存在"}), 404
        content = (row["content"] or "").strip()
    if not content:
        return jsonify({"ok": False, "msg": "笔记内容为空，无法分析"}), 400

    name, model, prov, err = _ai_target()
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    user = f"标题：{row['title'] or '（无）'}\n\n正文：\n{content[:AI_INPUT_MAX]}"
    text, err = _chat(prov, model, [
        {"role": "system", "content": AI_PROMPTS[mode]},
        {"role": "user", "content": user},
    ])
    if err:
        return jsonify({"ok": False, "msg": err}), 502

    with get_db() as conn:
        conn.execute("UPDATE notes SET ai_result=?, ai_model=?, "
                     "ai_at=datetime('now','localtime') WHERE id=?",
                     (text, f"{name} · {model}", nid))
        conn.commit()
        note = _note_row(conn.execute("SELECT * FROM notes WHERE id=?", (nid,)).fetchone())
    return jsonify({"ok": True, "msg": "分析完成", "note": note})


# ---------------------------------------------------------------- 旅游规划（trip）
# 设计要点：
#   · 「一次旅行」= trips 一行。有起止日期后天数由日期推出来，不单独存；trip_days 只在
#     用户给某天起了主题时才写一行（懒创建）。
#   · 行程条目（几点去哪）和待办（要办的事）是两回事：条目进 trip_items，
#     待办就是 tasks + trip_id —— 不建第二套任务系统。
#   · 列表页只吃 _trips_summary()（几条聚合 SQL 算完），明细走 GET /trips/<id>；
#     否则 /bootstrap 会随行程条目线性变胖。
TRIP_STATUS = ("idea", "planning", "fixed", "ongoing", "done")
TRIP_STATUS_LABEL = {"idea": "构想", "planning": "规划中", "fixed": "已定档",
                     "ongoing": "进行中", "done": "已结束"}
_TRIP_RANK = {"ongoing": 0, "fixed": 1, "planning": 2, "idea": 3, "done": 4}

TRIP_KINDS = ("sight", "food", "trans", "hotel", "shop", "act", "other")
TRIP_KIND_LABEL = {"sight": "景点", "food": "餐饮", "trans": "交通", "hotel": "住宿",
                   "shop": "购物", "act": "活动", "other": "其他"}
TRIP_ITEM_STATUS = ("idea", "booked", "done")

BUDGET_CATS = ("trans", "stay", "food", "ticket", "shop", "other")
BUDGET_LABEL = {"trans": "交通", "stay": "住宿", "food": "餐饮",
                "ticket": "门票", "shop": "购物", "other": "其他"}

CHECK_GROUPS = ("证件", "衣物", "电子", "药品", "其他")


def _money(v):
    try:
        return round(float(v or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def _trip_dates(row):
    return _as_date(row["start_date"]), _as_date(row["end_date"])


def _trip_day_count(row, max_day=0):
    """天数：起止都有就算差值；只有开始日算 1 天；都没有就看已排到第几天。"""
    s, e = _trip_dates(row)
    if s and e and e >= s:
        return (e - s).days + 1
    if s:
        return 1
    return max(int(max_day or 0), 1)


def _trip_day_date(row, idx):
    s, _ = _trip_dates(row)
    if not s:
        return ""
    return (s + datetime.timedelta(days=max(0, int(idx) - 1))).isoformat()


def _weekday_label(date_str):
    d = _as_date(date_str)
    return ("周" + WD_NAMES[d.isoweekday() - 1]) if d else ""


def _trip_date_label(row):
    s, e = _trip_dates(row)
    if s and e:
        return "%s → %s" % (s.isoformat()[5:], e.isoformat()[5:])
    if s:
        return "%s 起" % s.isoformat()[5:]
    return "未定档"


def _trip_countdown(row, today):
    """返回 (文案, 今天是第几天)。"""
    s, e = _trip_dates(row)
    td = _as_date(today)
    if not s or not td:
        return "", 0
    end = e or s
    if s <= td <= end:
        n = (td - s).days + 1
        return "进行中 D%d" % n, n
    if td < s:
        return "还有 %d 天" % (s - td).days, 0
    return "已结束", 0


def _trip_summary_row(r, today, item_s=None, task_s=None, bud=None, chk=None):
    d = dict(r)
    mx = int(item_s["mx"] or 0) if item_s else 0
    d["day_count"] = _trip_day_count(r, mx)
    d["item_total"] = int(item_s["n"] or 0) if item_s else 0
    d["item_done"] = int(item_s["d"] or 0) if item_s else 0
    d["item_cost"] = _money(item_s["cost"]) if item_s else 0
    d["task_total"] = int(task_s["n"] or 0) if task_s else 0
    d["task_done"] = int(task_s["d"] or 0) if task_s else 0
    d["budget_plan"] = _money(bud["p"]) if bud and _money(bud["p"]) else _money(r["budget_total"])
    d["budget_actual"] = _money(bud["a"]) if bud else 0
    d["check_open"] = int(chk["o"] or 0) if chk else 0
    d["status_label"] = TRIP_STATUS_LABEL.get(d["status"], d["status"])
    d["date_label"] = _trip_date_label(r)
    d["countdown"], d["today_day"] = _trip_countdown(r, today)
    d["budget_total"] = _money(r["budget_total"])
    return d


def _trip_sort_key(d):
    return (_TRIP_RANK.get(d["status"], 3), d["start_date"] or "9999-99-99", -d["id"])


def _trips_summary(conn, today, files=None):
    rows = conn.execute("SELECT * FROM trips").fetchall()
    if not rows:
        return []
    items = {r["trip_id"]: r for r in conn.execute(
        "SELECT trip_id, COUNT(*) n, SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) d,"
        " MAX(day_index) mx, SUM(cost) cost FROM trip_items GROUP BY trip_id")}
    tasks = {r["trip_id"]: r for r in conn.execute(
        "SELECT trip_id, COUNT(*) n, SUM(done) d FROM tasks WHERE trip_id>0 GROUP BY trip_id")}
    budget = {r["trip_id"]: r for r in conn.execute(
        "SELECT trip_id, SUM(plan) p, SUM(actual) a FROM trip_budget GROUP BY trip_id")}
    checks = {r["trip_id"]: r for r in conn.execute(
        "SELECT trip_id, SUM(CASE WHEN done=0 THEN 1 ELSE 0 END) o "
        "FROM trip_checklist GROUP BY trip_id")}
    out = []
    for r in rows:
        d = _trip_summary_row(r, today, items.get(r["id"]), tasks.get(r["id"]),
                              budget.get(r["id"]), checks.get(r["id"]))
        d.update((files or {}).get(("trip", r["id"]), EMPTY_FILES))
        out.append(d)
    out.sort(key=_trip_sort_key)
    return out


def _trip_budget_rows(conn, tid):
    have = {r["category"]: dict(r) for r in conn.execute(
        "SELECT * FROM trip_budget WHERE trip_id=?", (tid,))}
    out = []
    for c in BUDGET_CATS:
        x = have.get(c) or {"id": 0, "trip_id": tid, "category": c, "plan": 0, "actual": 0}
        x["plan"] = _money(x["plan"])
        x["actual"] = _money(x["actual"])
        x["label"] = BUDGET_LABEL[c]
        out.append(x)
    return out


def _trip_checks(conn, tid):
    return [{"id": r["id"], "grp": r["grp"], "title": r["title"],
             "done": bool(r["done"]), "sort_order": r["sort_order"]}
            for r in conn.execute(
                "SELECT * FROM trip_checklist WHERE trip_id=? ORDER BY sort_order, id", (tid,))]


def _trip_item_row(r):
    d = dict(r)
    d["cost"] = _money(d["cost"])
    d["kind_label"] = TRIP_KIND_LABEL.get(d["kind"], d["kind"])
    return d


def _trip_detail(conn, tid, today, files=None):
    r = conn.execute("SELECT * FROM trips WHERE id=?", (tid,)).fetchone()
    if not r:
        return None
    if files is None:
        files = _files_index(conn)
    raw_items = [_trip_item_row(x) for x in conn.execute(
        "SELECT * FROM trip_items WHERE trip_id=? "
        "ORDER BY day_index, (time=''), time, sort_order, id", (tid,))]
    for it in raw_items:
        it.update(files.get(("trip_item", it["id"]), EMPTY_FILES))
    mx = max([x["day_index"] for x in raw_items], default=0)
    days = _trip_day_count(r, mx)
    titles = {x["day_index"]: dict(x) for x in conn.execute(
        "SELECT * FROM trip_days WHERE trip_id=?", (tid,))}
    day_list = []
    for i in range(1, days + 1):
        dt = _trip_day_date(r, i)
        d = titles.get(i) or {}
        day_list.append({
            "day_index": i, "date": dt, "weekday": _weekday_label(dt),
            "title": d.get("title", ""), "note": d.get("note", ""),
            "items": [x for x in raw_items if x["day_index"] == i],
        })
    tasks = [_task_node(conn, x, today, files) for x in conn.execute(
        "SELECT * FROM tasks WHERE trip_id=? ORDER BY done, " + _PRI_ORDER + ", id", (tid,))]

    item_s = {"n": len(raw_items),
              "d": sum(1 for x in raw_items if x["status"] == "done"),
              "mx": mx, "cost": sum(x["cost"] for x in raw_items)}
    task_s = {"n": len(tasks), "d": sum(1 for x in tasks if x["done"])}
    budget = _trip_budget_rows(conn, tid)
    bud_s = {"p": sum(x["plan"] for x in budget), "a": sum(x["actual"] for x in budget)}
    checks = _trip_checks(conn, tid)
    out = _trip_summary_row(r, today, item_s, task_s, bud_s,
                            {"o": sum(1 for c in checks if not c["done"])})
    out["days"] = day_list
    out["items"] = raw_items
    out["budget"] = budget
    out["checklist"] = checks
    out["tasks"] = tasks
    out.update(files.get(("trip", r["id"]), EMPTY_FILES))
    return out


def _trip_body(body, row=None):
    def pick(k, default=""):
        if k in body:
            return body.get(k)
        return row[k] if row is not None else default

    title = str(pick("title") or "").strip()
    if not title:
        return None, "标题不能为空"
    if len(title) > 60:
        return None, "标题太长了（≤60 字）"
    status = str(pick("status") or "idea")
    if status not in TRIP_STATUS:
        status = "idea"
    start = str(pick("start_date") or "").strip()[:10]
    end = str(pick("end_date") or "").strip()[:10]
    if start and not _as_date(start):
        start = ""
    if end and not _as_date(end):
        end = ""
    if start and end and end < start:          # 写反了直接换，不让用户去猜
        start, end = end, start
    try:
        people = max(1, min(99, int(pick("people") or 1)))
    except (TypeError, ValueError):
        people = 1
    try:
        order = int(pick("sort_order") or 0)
    except (TypeError, ValueError):
        order = 0
    cur = str(pick("currency") or "CNY").strip().upper()[:6] or "CNY"
    return {
        "title": title,
        "dest": str(pick("dest") or "").strip()[:40],
        "start_date": start, "end_date": end, "status": status, "currency": cur,
        "budget_total": max(0.0, _money(pick("budget_total"))),
        "people": people,
        "note": str(pick("note") or "").strip()[:1000],
        "sort_order": order,
    }, None


def _item_body(body, row=None):
    def pick(k, default=""):
        if k in body:
            return body.get(k)
        return row[k] if row is not None else default

    title = str(pick("title") or "").strip()
    if not title:
        return None, "写个标题"
    if len(title) > 80:
        return None, "标题太长了（≤80 字）"
    kind = str(pick("kind") or "sight")
    if kind not in TRIP_KINDS:
        kind = "other"
    status = str(pick("status") or "idea")
    if status not in TRIP_ITEM_STATUS:
        status = "idea"
    t = str(pick("time") or "").strip()[:5]
    m = re.match(r"^(\d{1,2}):(\d{2})$", t) if t else None
    if m and 0 <= int(m.group(1)) <= 23 and 0 <= int(m.group(2)) <= 59:
        t = "%02d:%02d" % (int(m.group(1)), int(m.group(2)))
    else:
        t = ""
    try:
        day = max(1, int(pick("day_index") or 1))
    except (TypeError, ValueError):
        day = 1
    try:
        minutes = max(0, min(1440, int(pick("minutes") or 0)))
    except (TypeError, ValueError):
        minutes = 0
    try:
        order = int(pick("sort_order") or 0)
    except (TypeError, ValueError):
        order = 0
    return {
        "day_index": day, "time": t, "title": title, "kind": kind,
        "place": str(pick("place") or "").strip()[:80],
        "minutes": minutes, "cost": max(0.0, _money(pick("cost"))), "status": status,
        "note": str(pick("note") or "").strip()[:200], "sort_order": order,
    }, None


@bp.route("/trips", methods=["POST"])
def trip_create():
    body = request.get_json(silent=True) or {}
    data, err = _trip_body(body)
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO trips(title,dest,start_date,end_date,status,currency,"
            "budget_total,people,note,sort_order) VALUES(:title,:dest,:start_date,"
            ":end_date,:status,:currency,:budget_total,:people,:note,:sort_order)", data)
        conn.commit()
        return jsonify({"ok": True, "id": cur.lastrowid, "msg": "已创建"})


@bp.route("/trips/<int:tid>", methods=["GET"])
def trip_get(tid):
    with get_db() as conn:
        d = _trip_detail(conn, tid, _today())
        if d is None:
            return jsonify({"ok": False, "msg": "行程不存在"}), 404
        return jsonify({"ok": True, "trip": d})


@bp.route("/trips/<int:tid>", methods=["PATCH"])
def trip_update(tid):
    body = request.get_json(silent=True) or {}
    with get_db() as conn:
        row = conn.execute("SELECT * FROM trips WHERE id=?", (tid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "行程不存在"}), 404
        data, err = _trip_body(body, row)
        if err:
            return jsonify({"ok": False, "msg": err}), 400
        conn.execute("""UPDATE trips SET title=:title, dest=:dest, start_date=:start_date,
                        end_date=:end_date, status=:status, currency=:currency,
                        budget_total=:budget_total, people=:people, note=:note,
                        sort_order=:sort_order, updated_at=datetime('now','localtime')
                        WHERE id=:id""", {**data, "id": tid})
        # 日期改短了：越界条目并入最后一天，别让数据「看起来丢了」
        clamped = 0
        if data["start_date"] and data["end_date"]:
            days = _trip_day_count(data)
            mx = conn.execute("SELECT MAX(day_index) m FROM trip_items WHERE trip_id=?",
                              (tid,)).fetchone()["m"] or 0
            if mx > days:
                conn.execute("UPDATE trip_items SET day_index=? WHERE trip_id=? AND day_index>?",
                             (days, tid, days))
                clamped = mx - days
        conn.commit()
        msg = "已更新"
        if clamped:
            msg = "已更新，%d 天之后的行程并入最后一天" % clamped
        return jsonify({"ok": True, "msg": msg})


@bp.route("/trips/<int:tid>", methods=["DELETE"])
def trip_delete(tid):
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM trips WHERE id=?", (tid,)).fetchone():
            return jsonify({"ok": False, "msg": "行程不存在"}), 404
        for t in ("trip_days", "trip_items", "trip_budget", "trip_checklist"):
            conn.execute("DELETE FROM %s WHERE trip_id=?" % t, (tid,))
        n = conn.execute("SELECT COUNT(*) c FROM tasks WHERE trip_id=?", (tid,)).fetchone()["c"]
        conn.execute("UPDATE tasks SET trip_id=0 WHERE trip_id=?", (tid,))   # 任务留着，只解绑
        conn.execute("DELETE FROM trips WHERE id=?", (tid,))
        _purge_orphan_files(conn)
        conn.commit()
        return jsonify({"ok": True, "msg": ("已删除（%d 条任务保留）" % n) if n else "已删除"})


@bp.route("/trips/<int:tid>/items", methods=["POST"])
def trip_item_add(tid):
    body = request.get_json(silent=True) or {}
    data, err = _item_body(body)
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM trips WHERE id=?", (tid,)).fetchone():
            return jsonify({"ok": False, "msg": "行程不存在"}), 404
        if not data["sort_order"]:
            data["sort_order"] = (conn.execute(
                "SELECT MAX(sort_order) m FROM trip_items WHERE trip_id=? AND day_index=?",
                (tid, data["day_index"])).fetchone()["m"] or 0) + 1
        cur = conn.execute(
            "INSERT INTO trip_items(trip_id,day_index,time,title,kind,place,minutes,"
            "cost,status,note,sort_order) VALUES(:trip_id,:day_index,:time,:title,:kind,"
            ":place,:minutes,:cost,:status,:note,:sort_order)", {**data, "trip_id": tid})
        conn.commit()
        return jsonify({"ok": True, "id": cur.lastrowid, "msg": "已加上",
                        "trip": _trip_detail(conn, tid, _today())})


@bp.route("/trip-items/<int:iid>", methods=["PATCH"])
def trip_item_update(iid):
    body = request.get_json(silent=True) or {}
    with get_db() as conn:
        row = conn.execute("SELECT * FROM trip_items WHERE id=?", (iid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "这条行程不存在"}), 404
        data, err = _item_body(body, row)
        if err:
            return jsonify({"ok": False, "msg": err}), 400
        conn.execute("""UPDATE trip_items SET day_index=:day_index, time=:time, title=:title,
                        kind=:kind, place=:place, minutes=:minutes, cost=:cost,
                        status=:status, note=:note, sort_order=:sort_order WHERE id=:id""",
                     {**data, "id": iid})
        conn.commit()
        return jsonify({"ok": True, "msg": "已更新",
                        "trip": _trip_detail(conn, row["trip_id"], _today())})


@bp.route("/trip-items/<int:iid>", methods=["DELETE"])
def trip_item_delete(iid):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM trip_items WHERE id=?", (iid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "这条行程不存在"}), 404
        conn.execute("DELETE FROM trip_items WHERE id=?", (iid,))
        conn.execute("DELETE FROM files WHERE owner_type='trip_item' AND owner_id=?", (iid,))
        conn.commit()
        return jsonify({"ok": True, "msg": "已删除",
                        "trip": _trip_detail(conn, row["trip_id"], _today())})


@bp.route("/trip-items/<int:iid>/move", methods=["POST"])
def trip_item_move(iid):
    body = request.get_json(silent=True) or {}
    with get_db() as conn:
        row = conn.execute("SELECT * FROM trip_items WHERE id=?", (iid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "这条行程不存在"}), 404
        try:
            day = max(1, int(body.get("day_index") or row["day_index"]))
            order = int(body.get("sort_order") or 0)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "msg": "参数不对"}), 400
        conn.execute("UPDATE trip_items SET day_index=?, sort_order=? WHERE id=?", (day, order, iid))
        conn.commit()
        return jsonify({"ok": True, "msg": "已移动",
                        "trip": _trip_detail(conn, row["trip_id"], _today())})


@bp.route("/trips/<int:tid>/days/<int:n>", methods=["PATCH"])
def trip_day_update(tid, n):
    """改当天主题（没有这行就建一行）。"""
    body = request.get_json(silent=True) or {}
    title = str(body.get("title") or "").strip()[:40]
    note = str(body.get("note") or "").strip()[:500]
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM trips WHERE id=?", (tid,)).fetchone():
            return jsonify({"ok": False, "msg": "行程不存在"}), 404
        conn.execute("INSERT INTO trip_days(trip_id,day_index,title,note) VALUES(?,?,?,?) "
                     "ON CONFLICT(trip_id,day_index) DO UPDATE SET title=excluded.title, "
                     "note=excluded.note", (tid, max(1, int(n)), title, note))
        conn.commit()
        return jsonify({"ok": True, "msg": "已保存", "trip": _trip_detail(conn, tid, _today())})


@bp.route("/trips/<int:tid>/budget", methods=["PUT"])
def trip_budget_save(tid):
    """整组提交 6 类预算（前端改完一次存，少发 6 个请求）。"""
    body = request.get_json(silent=True) or {}
    rows = body.get("rows") or []
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM trips WHERE id=?", (tid,)).fetchone():
            return jsonify({"ok": False, "msg": "行程不存在"}), 404
        for r in rows:
            c = str(r.get("category") or "")
            if c not in BUDGET_CATS:
                continue
            conn.execute("INSERT INTO trip_budget(trip_id,category,plan,actual) VALUES(?,?,?,?) "
                         "ON CONFLICT(trip_id,category) DO UPDATE SET plan=excluded.plan, "
                         "actual=excluded.actual",
                         (tid, c, max(0.0, _money(r.get("plan"))), max(0.0, _money(r.get("actual")))))
        total = conn.execute("SELECT SUM(plan) p FROM trip_budget WHERE trip_id=?",
                             (tid,)).fetchone()["p"] or 0
        conn.execute("UPDATE trips SET budget_total=?, updated_at=datetime('now','localtime') "
                     "WHERE id=?", (_money(total), tid))
        conn.commit()
        return jsonify({"ok": True, "msg": "预算已存", "trip": _trip_detail(conn, tid, _today())})


@bp.route("/trips/<int:tid>/checklist", methods=["POST"])
def trip_check_add(tid):
    """加一条清单项；传 titles 数组则批量加（模板用）。"""
    body = request.get_json(silent=True) or {}
    grp = str(body.get("grp") or "其他").strip()[:10]
    titles = body.get("titles")
    if titles is None:
        titles = [str(body.get("title") or "").strip()]
    titles = [str(t).strip()[:60] for t in titles if str(t or "").strip()]
    if not titles:
        return jsonify({"ok": False, "msg": "写点什么"}), 400
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM trips WHERE id=?", (tid,)).fetchone():
            return jsonify({"ok": False, "msg": "行程不存在"}), 404
        base = (conn.execute("SELECT MAX(sort_order) m FROM trip_checklist WHERE trip_id=?",
                             (tid,)).fetchone()["m"] or 0) + 1
        for i, t in enumerate(titles):
            conn.execute("INSERT INTO trip_checklist(trip_id,grp,title,sort_order) "
                         "VALUES(?,?,?,?)", (tid, grp, t, base + i))
        conn.commit()
        return jsonify({"ok": True, "msg": "已加上 %d 条" % len(titles),
                        "trip": _trip_detail(conn, tid, _today())})


@bp.route("/trip-checklist/<int:cid>", methods=["PATCH"])
def trip_check_update(cid):
    body = request.get_json(silent=True) or {}
    with get_db() as conn:
        row = conn.execute("SELECT * FROM trip_checklist WHERE id=?", (cid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "这一项不存在"}), 404
        done = int(bool(body["done"])) if "done" in body else row["done"]
        title = str(body["title"]).strip()[:60] if "title" in body else row["title"]
        grp = str(body["grp"]).strip()[:10] if "grp" in body else row["grp"]
        conn.execute("UPDATE trip_checklist SET done=?, title=?, grp=? WHERE id=?",
                     (done, title, grp, cid))
        conn.commit()
        return jsonify({"ok": True, "msg": "已更新",
                        "trip": _trip_detail(conn, row["trip_id"], _today())})


@bp.route("/trip-checklist/<int:cid>", methods=["DELETE"])
def trip_check_delete(cid):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM trip_checklist WHERE id=?", (cid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "这一项不存在"}), 404
        conn.execute("DELETE FROM trip_checklist WHERE id=?", (cid,))
        conn.commit()
        return jsonify({"ok": True, "msg": "已删除",
                        "trip": _trip_detail(conn, row["trip_id"], _today())})


# ---------------------------------------------------------------- 旅游地图（腾讯位置服务）
# 额度/缓存/调用记录都在 map_tencent.py 里统一处理，这里只做参数整理与出参。
MAP_KIND_COLOR = mapt.KIND_COLOR


@bp.route("/map/status", methods=["GET"])
def map_status():
    """地图是否可用 + 今日额度用量 + 最近调用记录（前端右栏和排查都用它）。"""
    cfg = mapt.load_cfg()
    return jsonify({
        "ok": True,
        "ready": mapt.key_ready(),
        "provider": cfg.get("provider") or "tencent",
        "size": cfg.get("size"),
        "scale": cfg.get("scale"),
        "hint": "" if mapt.key_ready() else "未配置 key：在 data/setting/map.json 填腾讯位置服务 key",
        "usage": mapt.usage(),
        "log": mapt.recent_log(30),
    })


@bp.route("/map/config", methods=["POST"])
def map_config():
    """改 key / 尺寸 / 日上限（不做设置页，先留接口）。"""
    body = request.get_json(silent=True) or {}
    patch = {}
    if "key" in body:
        patch["key"] = str(body.get("key") or "").strip()
    if "scale" in body:
        patch["scale"] = 2 if int(body.get("scale") or 1) == 2 else 1
    if isinstance(body.get("size"), dict):
        patch["size"] = {"w": max(50, min(1680, int(body["size"].get("w") or 244))),
                         "h": max(50, min(1200, int(body["size"].get("h") or 252)))}
    if isinstance(body.get("daily_cap"), dict):
        patch["daily_cap"] = {str(k): max(0, int(v)) for k, v in body["daily_cap"].items()}
    mapt.save_cfg(patch)
    return jsonify({"ok": True, "ready": mapt.key_ready(), "msg": "已保存"})


@bp.route("/map/img/<path:name>")
def map_img(name):
    """回本地缓存的静态图（浏览器打的永远是这个地址，key 不会出现在前端）。"""
    return send_from_directory(mapt.IMG_DIR, name, max_age=86400)


@bp.route("/map/log", methods=["GET"])
def map_log():
    n = max(1, min(500, int(request.args.get("n") or 50)))
    return jsonify({"ok": True, "log": mapt.recent_log(n), "usage": mapt.usage()})


@bp.route("/map/day/<int:tid>")
def map_day(tid):
    """某行程（可选某一天）的静态地图。

    流程：条目地点 → 缓存/接口取坐标 → 拼标注 + 连线 → 出图（命中缓存就 0 额度）。
    每个地点的坐标落 map_geo 表，同一地点这辈子只花一次额度。
    """
    day = int(request.args.get("day") or 0)
    force = request.args.get("force") in ("1", "true", "yes")
    cfg = mapt.load_cfg()
    try:
        size = {
            "w": max(50, min(1680, int(request.args.get("w") or cfg["size"]["w"]))),
            "h": max(50, min(1200, int(request.args.get("h") or cfg["size"]["h"]))),
        }
    except (TypeError, ValueError):
        size = dict(cfg["size"])
    scale = 2 if int(request.args.get("scale") or cfg.get("scale") or 2) == 2 else 1

    with get_db() as conn:
        d = _trip_detail(conn, tid, _today())
        if d is None:
            return jsonify({"ok": False, "msg": "行程不存在"}), 404
        items = [x for x in d["items"] if not day or x["day_index"] == day]
        city = d.get("dest") or ""
        points, missing, nocache = [], [], 0
        api_err, quota_hit = "", False
        for it in items:
            place = (it.get("place") or "").strip()
            if not place:
                continue
            g = mapt.geocode(conn, city, place)
            if g.get("ok"):
                if g.get("src") != "cache":
                    nocache += 1
                points.append({
                    "id": it["id"], "title": it["title"], "place": place,
                    "time": it.get("time") or "", "kind": it.get("kind") or "other",
                    "lat": g["lat"], "lng": g["lng"],
                    "color": MAP_KIND_COLOR.get(it.get("kind") or "other", "gray"),
                })
            elif g.get("src") in ("api", "quota"):
                # key 不对 / 接口没开通 / 额度到顶：后面的地点也会一样失败，直接停手省额度
                api_err = g.get("msg") or "接口返回错误"
                quota_hit = g.get("src") == "quota"
                break
            else:
                missing.append({"place": place, "why": g.get("src") or "miss"})

    if not mapt.key_ready():
        return jsonify({"ok": False, "need_key": True,
                        "msg": "未配置腾讯位置服务 key",
                        "points": points, "missing": missing,
                        "usage": mapt.usage()})
    if api_err and not (quota_hit and points):
        # 121/120 是额度问题（key 本身是好的）：已经解出坐标的照常出图，不整块报错
        if quota_hit:
            return jsonify({"ok": False, "need_quota": True,
                            "msg": "今日额度已用完 · 今晚 0 点自动恢复",
                            "detail": api_err,
                            "points": points, "missing": missing,
                            "usage": mapt.usage(), "log": mapt.recent_log(6)})
        return jsonify({"ok": False, "need_config": True,
                        "msg": "腾讯位置服务拒绝了请求：" + api_err,
                        "points": points, "missing": missing,
                        "usage": mapt.usage(), "log": mapt.recent_log(6)})

    res = mapt.render_day_map(points, size=size, scale=scale, force=force) if points else \
        {"ok": False, "msg": "这天还没有带地点的条目"}
    out = {
        "ok": bool(res.get("ok")),
        "msg": res.get("msg") or "",
        "need_quota": bool(res.get("need_quota")),
        "detail": res.get("detail") or "",
        "img": ("/map/img/" + res["img"]) if res.get("img") else "",
        "cached": bool(res.get("cached")),
        "size": size, "scale": scale,
        "points": [{"id": p["id"], "time": p["time"], "place": p["place"],
                    "title": p["title"], "kind": p["kind"]} for p in points],
        "missing": missing,
        "geo_calls": nocache,
        "usage": mapt.usage(),
        "log": mapt.recent_log(6),
    }
    return jsonify(out)


# ---------------------------------------------------------------- 时间线
# 时间线不新建表：把库里**本来就有日期的**对象按日期摊到一条轴上
#   tasks.due            任务截止
#   goals.expect_date    目标期望完成
#   goal_krs.due         关键结果截止
#   plan_okrs.due        计划的 KR 截止
#   trips.start/end_date 行程起止
#   files.at             挂在任意对象上的「时间节点」链接/图片
# 好处是不用第二套录入，坏处是件数取决于你有没有填日期 —— 所以接口把
# 「有多少对象没填日期」也一并回出去，前端能直说「还有 N 个任务没设截止日」。

TIMELINE_KINDS = {
    "task": {"label": "任务", "tab": "tasks"},
    "goal": {"label": "目标", "tab": "goals"},
    "kr":   {"label": "关键结果", "tab": "goals"},
    "plan": {"label": "计划", "tab": "plans"},
    "trip": {"label": "行程", "tab": "trips"},
    "link": {"label": "节点", "tab": "tasks"},
}


def _tl_item(kind, day, title, sub="", done=False, ref_id=None, ref_tab=None, extra=None):
    return {
        "kind": kind,
        "kind_label": TIMELINE_KINDS.get(kind, {}).get("label", kind),
        "tab": ref_tab or TIMELINE_KINDS.get(kind, {}).get("tab", ""),
        "date": day,
        "title": title or "（未命名）",
        "sub": sub or "",
        "done": bool(done),
        "ref_id": ref_id,
        "extra": extra or {},
    }


@bp.route("/timeline")
def timeline():
    """按日期汇总的时间线（月份分组交给前端）。

    参数：scope=all|future|past（默认 all）、kinds=（逗号分隔，默认全给）、limit
    """
    scope = (request.args.get("scope") or "all").lower()
    want = (request.args.get("kinds") or ",".join(TIMELINE_KINDS)).split(",")
    want = {k.strip() for k in want if k.strip() in TIMELINE_KINDS}
    try:
        limit = max(20, min(int(request.args.get("limit") or 500), 2000))
    except (TypeError, ValueError):
        limit = 500
    today = _today()
    items, undated = [], {}

    with get_db() as conn:
        if "task" in want:
            rows = conn.execute(
                "SELECT id,title,due,done,grp,priority,progress_manual FROM tasks"
                " WHERE due<>''").fetchall()
            for r in rows:
                items.append(_tl_item(
                    "task", r["due"], r["title"],
                    sub=(r["grp"] or "未分组"),
                    done=bool(r["done"]), ref_id=r["id"], extra={
                        "priority": r["priority"] or "",
                        "overdue": (not r["done"]) and r["due"] < today,
                    }))
            n = conn.execute("SELECT COUNT(*) c FROM tasks WHERE due='' AND done=0").fetchone()
            undated["task"] = n["c"] if n else 0

        if "goal" in want:
            rows = conn.execute(
                "SELECT id,title,expect_date,done FROM goals WHERE expect_date<>''").fetchall()
            for r in rows:
                items.append(_tl_item("goal", r["expect_date"], r["title"],
                                      sub="目标", done=bool(r["done"]), ref_id=r["id"]))

        if "kr" in want:
            rows = conn.execute(
                "SELECT k.id,k.title,k.due,k.progress,g.title gname FROM goal_krs k"
                " LEFT JOIN goals g ON g.id=k.goal_id WHERE k.due<>''").fetchall()
            for r in rows:
                items.append(_tl_item("kr", r["due"], r["title"],
                                      sub=(r["gname"] or "目标") + " · 关键结果",
                                      done=(r["progress"] or 0) >= 100,
                                      ref_id=r["id"],
                                      extra={"progress": r["progress"] or 0}))

        if "plan" in want:
            rows = conn.execute(
                "SELECT k.id,k.key_result,k.due,k.progress,p.title pname FROM plan_okrs k"
                " LEFT JOIN plans p ON p.id=k.plan_id WHERE k.due<>''").fetchall()
            for r in rows:
                items.append(_tl_item("plan", r["due"], r["key_result"],
                                      sub=(r["pname"] or "计划") + " · 计划 KR",
                                      done=(r["progress"] or 0) >= 100,
                                      ref_id=r["id"],
                                      extra={"progress": r["progress"] or 0}))

        if "trip" in want:
            rows = conn.execute(
                "SELECT id,title,dest,start_date,end_date,status FROM trips"
                " WHERE start_date<>'' OR end_date<>''").fetchall()
            for r in rows:
                day = r["start_date"] or r["end_date"]
                span = (r["start_date"] or "?") + (" → " + r["end_date"] if r["end_date"] else "")
                items.append(_tl_item("trip", day, r["title"],
                                      sub=(r["dest"] or "") + " · " + span,
                                      done=(r["status"] == "done"),
                                      ref_id=r["id"],
                                      extra={"end_date": r["end_date"] or "",
                                             "status": r["status"] or ""}))

        if "link" in want:
            rows = conn.execute(
                "SELECT id,owner_type,owner_id,kind,title,url,note,at FROM files"
                " WHERE at<>''").fetchall()
            for r in rows:
                items.append(_tl_item("link", r["at"], r["title"] or r["url"],
                                      sub=(r["owner_type"] or "") + " · " + (r["note"] or "时间节点"),
                                      ref_id=r["id"], ref_tab="tasks",
                                      extra={"url": r["url"] or "", "owner_type": r["owner_type"]}))

    # 逾期未完成排在最前（时间线如果按日期升序，逾期的会沉到最上面反而看不到"急"）
    if scope == "future":
        items = [x for x in items if x["date"] >= today]
    elif scope == "past":
        items = [x for x in items if x["date"] < today]

    items.sort(key=lambda x: (x["date"], 0 if x["kind"] == "trip" else 1, x["title"]))

    counts = {}
    for it in items:
        counts[it["kind"]] = counts.get(it["kind"], 0) + 1
    today_items = [x for x in items if x["date"] == today]
    overdue = [x for x in items if x["date"] < today and not x["done"]]

    return jsonify({
        "ok": True,
        "today": today,
        "scope": scope,
        "items": items[:limit],
        "total": len(items),
        "truncated": len(items) > limit,
        "counts": counts,
        "kinds": [{"k": k, "label": v["label"], "n": counts.get(k, 0)}
                  for k, v in TIMELINE_KINDS.items()],
        "today_count": len(today_items),
        "overdue_count": len(overdue),
        # 有对象但没填日期 —— 时间线看不到它们，得让用户知道为什么
        "undated": undated,
        "range": {"min": items[0]["date"] if items else "",
                  "max": items[-1]["date"] if items else ""},
    })
