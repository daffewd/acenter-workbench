# -*- coding: utf-8 -*-
"""考试节点 → 桌面日历 / 倒计时（主进程侧只读模块）。

数据源只有一份：`data/gongkao/schedules.json`（公考助手的考试时间线，人工摘自公告原文）。
这里不做任何推断：日期、时段、备注全部照搬，缺就留空；`date` 只写年月（如 "2027-01"）的
节点视为「本月内、具体日待定」，只在月级提示里出现，不硬塞进某一天。

看哪几场考试由 `data/setting/exam_watch.json` 决定（缺省 国考 + 京考）：

    {"codes": ["guokao", "bj"]}

接口（见 server.py）：
    GET /api/widgets/calendar/month?y=&m=   月历（待办 + 考试节点 + 倒计时）
    GET /api/widgets/exam/countdown          只剩倒计时（桌面时钟那行用，轻量）
"""
import datetime
import json
import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEDULES = os.path.join(BASE_DIR, "data", "gongkao", "schedules.json")
WATCH = os.path.join(BASE_DIR, "data", "setting", "exam_watch.json")

DEFAULT_CODES = ["guokao", "bj"]

KIND_LABEL = {
    "announce": "公告",
    "register": "报名",
    "review": "资格审查",
    "pay": "缴费",
    "ticket": "准考证",
    "subject": "专业科目",
    "written": "笔试",
    "score": "成绩",
    "other": "其他",
}
# 这些节点的「截止日」是要盯着办的死线（报名/缴费/准考证），倒计时优先提示
DEADLINE_KINDS = ("register", "pay", "ticket")
WEEK_CN = ("一", "二", "三", "四", "五", "六", "日")

_cache = {"mtime": None, "data": None}


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def load():
    """读时间线（按 mtime 缓存；改 schedules.json 不用重启）。"""
    try:
        mtime = os.path.getmtime(SCHEDULES)
    except OSError:
        return {}
    if _cache["mtime"] != mtime:
        _cache["data"] = _read_json(SCHEDULES, {})
        _cache["mtime"] = mtime
    return _cache["data"] or {}


def watched():
    """要挂到日历上的考试：[(code, exam_dict)]，顺序即显示顺序。"""
    raw = load().get("exams") or {}
    codes = _read_json(WATCH, {}).get("codes") or DEFAULT_CODES
    out = []
    for code in codes:
        if code == "guokao":
            ex = raw.get("guokao")
        else:
            ex = (raw.get("province") or {}).get(code)
        if ex:
            out.append((code, ex))
    return out


def _as_date(s):
    """'2026-11-29' → date；'2027-01' / '' / 非法 → None（月级或不精确的节点不进日历格）。"""
    try:
        return datetime.date.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def _ev(code, ex, e, day, phase):
    """把 schedules 里的一条 event 展开成「某一天的节点」。"""
    kind = e.get("kind") or "other"
    return {
        "exam": code,
        "exam_short": ex.get("short") or code,
        "kind": kind,
        "kind_label": KIND_LABEL.get(kind, "节点"),
        "title": e.get("title") or "",
        "time": e.get("time") or "",
        "end_time": e.get("end_time") or "",
        "end_date": e.get("end_date") or "",
        "note": e.get("note") or "",
        "phase": phase,          # single / start / mid / end
        "date": day.isoformat(),
        "is_deadline": kind in DEADLINE_KINDS,
        "is_exam_day": kind in ("written", "subject"),
    }


def month_events(y, m):
    """[(date_iso, [event…])]：本月内每一天的考试节点（跨天节点每天一条，标 start/mid/end）。

    另外返回 `month_only`：日期只精确到「月」的节点（如「2027 年 1 月出成绩」）。
    """
    first = datetime.date(y, m, 1)
    nxt = datetime.date(y + (1 if m == 12 else 0), 1 if m == 12 else m + 1, 1)
    last = nxt - datetime.timedelta(days=1)
    days, month_only = {}, []
    for code, ex in watched():
        for e in ex.get("events") or []:
            start = _as_date(e.get("date"))
            if start is None:
                if str(e.get("date") or "").startswith("%04d-%02d" % (y, m)):
                    month_only.append({
                        "exam": code, "exam_short": ex.get("short") or code,
                        "kind": e.get("kind") or "other",
                        "kind_label": KIND_LABEL.get(e.get("kind") or "other", "节点"),
                        "title": e.get("title") or "", "note": e.get("note") or "",
                        "date": e.get("date") or "",
                    })
                continue
            end = _as_date(e.get("end_date")) or start
            if end < start:                                    # 数据写反了也别丢
                end, start = start, end
            if end < first or start > last:
                continue
            d = max(start, first)
            stop = min(end, last)
            while d <= stop:
                phase = "single" if start == end else (
                    "start" if d == start else ("end" if d == stop else "mid"))
                days.setdefault(d.isoformat(), []).append(_ev(code, ex, e, d, phase))
                d += datetime.timedelta(days=1)
    for k in days:
        days[k].sort(key=lambda x: (0 if x["is_exam_day"] else 1, x["time"] or "99:99"))
    return days, month_only


def _days(d):
    return (d - datetime.date.today()).days


def _short_title(title):
    """「行政职业能力测验」直接取前两个字会变成「行政」→ 单独给个短名。"""
    t = title or ""
    if "行政职业能力" in t:
        return "行测"
    if "申论" in t:
        return "申论"
    return t[:4]


def _hint_day(d):
    return "%d-%02d 周%s" % (d.month, d.day, WEEK_CN[d.weekday()])


def countdowns(today=None):
    """倒计时：每场考试的「笔试」天数 + 最近 10 天内要办的死线。

    只报还能赶上的（过去的不显示）；笔试当天返回 0（前端显示「今天」）。
    """
    today = today or datetime.date.today()
    exams, deadlines = [], []
    for code, ex in watched():
        evs = ex.get("events") or []
        written = [e for e in evs if e.get("kind") == "written" and _as_date(e.get("date"))]
        if written:
            wd = min(_as_date(e.get("date")) for e in written)
            left = (wd - today).days
            if left >= 0:
                same = [e for e in written if _as_date(e.get("date")) == wd]
                subs = " · ".join(
                    "%s %s" % (_short_title(e.get("title")), e.get("time") or "")
                    for e in same if e.get("time"))
                exams.append({
                    "exam": code, "exam_short": ex.get("short") or code,
                    "label": (ex.get("short") or code).replace("2027 ", "") + "笔试",
                    "date": wd.isoformat(), "date_text": _hint_day(wd),
                    "days": left, "sub": subs,
                })
        for e in evs:
            kind = e.get("kind") or ""
            if kind not in DEADLINE_KINDS:
                continue
            start = _as_date(e.get("date"))
            if start is None:
                continue
            end = _as_date(e.get("end_date")) or start
            left = (end - today).days
            if left < 0 or left > 10:
                continue                       # 早就过去了 / 还远，不占地方
            deadlines.append({
                "exam": code,
                "exam_short": (ex.get("short") or code).replace("2027 ", ""),
                "kind": kind, "kind_label": KIND_LABEL.get(kind, "节点"),
                "title": e.get("title") or "",
                "date": end.isoformat(), "date_text": _hint_day(end),
                "time": e.get("end_time") or e.get("time") or "",
                "days": left,
                "state": "open" if start <= today <= end else "soon",
                "note": e.get("note") or "",
            })
    exams.sort(key=lambda x: x["days"])
    deadlines.sort(key=lambda x: x["days"])
    return {"exams": exams, "deadlines": deadlines, "today": today.isoformat()}
