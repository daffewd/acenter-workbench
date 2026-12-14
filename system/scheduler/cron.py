# -*- coding: utf-8 -*-
"""最小 cron 解析器（5 段：分 时 日 月 周）。

支持 *、*/n、a-b、a-b/n、逗号列表、单值；周字段 0/7 都表示周日。
只做「下一次触发时间」计算，不依赖任何第三方库。
"""
from datetime import datetime, timedelta

_FIELDS = (
    ("minute", 0, 59),
    ("hour", 0, 23),
    ("day", 1, 31),
    ("month", 1, 12),
    ("weekday", 0, 6),
)


def _parse_field(text, lo, hi, weekday=False):
    """返回允许值集合；解析失败抛 ValueError。"""
    values = set()
    for part in str(text).split(","):
        part = part.strip()
        if not part:
            raise ValueError("空字段")
        step = 1
        if "/" in part:
            part, raw_step = part.split("/", 1)
            step = int(raw_step)
            if step <= 0:
                raise ValueError("步长必须为正")
        if part in ("*", "?"):
            start, end = lo, hi
        elif "-" in part:
            a, b = part.split("-", 1)
            start, end = int(a), int(b)
        else:
            start = end = int(part)
        if weekday:
            start = 0 if start == 7 else start
            end = 0 if end == 7 else end
        if start < lo or end > hi or end < start:
            raise ValueError("越界: %s" % part)
        values.update(range(start, end + 1, step))
    return values


class Cron:
    def __init__(self, expr):
        parts = str(expr or "").split()
        if len(parts) != 5:
            raise ValueError("cron 需要 5 段: 分 时 日 月 周")
        self.expr = " ".join(parts)
        self.minute = _parse_field(parts[0], 0, 59)
        self.hour = _parse_field(parts[1], 0, 23)
        self.day = _parse_field(parts[2], 1, 31)
        self.month = _parse_field(parts[3], 1, 12)
        self.weekday = _parse_field(parts[4], 0, 6, weekday=True)
        # 5=周日 的写法在 Python 里 weekday() 周一=0，需要再转
        self._dom_any = parts[2] in ("*", "?")
        self._dow_any = parts[4] in ("*", "?")

    def matches(self, dt):
        if dt.minute not in self.minute or dt.hour not in self.hour:
            return False
        if dt.month not in self.month:
            return False
        py_dow = (dt.weekday() + 1) % 7          # 周一=0 → 周日=0
        dom_ok = dt.day in self.day
        dow_ok = py_dow in self.weekday
        if self._dom_any and self._dow_any:
            return True
        if self._dom_any:
            return dow_ok
        if self._dow_any:
            return dom_ok
        return dom_ok or dow_ok                  # 标准 cron 的「或」语义

    def next_after(self, dt, limit_days=400):
        cur = dt.replace(second=0, microsecond=0) + timedelta(minutes=1)
        end = cur + timedelta(days=limit_days)
        while cur <= end:
            if self.matches(cur):
                return cur
            cur += timedelta(minutes=1)
        return None


def validate(expr):
    try:
        Cron(expr)
        return None
    except Exception as exc:                 # noqa: BLE001
        return str(exc)
