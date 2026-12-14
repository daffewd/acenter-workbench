# -*- coding: utf-8 -*-
"""可行动性打分 —— 唯一口径（docs/wool_羊毛看板设计开发文档.md §8.3）。

前端不参与计算：列表直接按 deal.priority 排序，倒计时也由这里算好下发。
权重沿用 ingest 的五因子风格，理由一并写死，避免口径漂移。
"""
import datetime
import math

WEIGHTS = {
    "reward": 0.35,      # 收益
    "urgency": 0.20,     # 临近度
    "threshold": 0.20,   # 门槛
    "certainty": 0.15,   # 确定性
    "freshness": 0.10,   # 新近度
}

TRUST_FACTOR = {"T0": 1.0, "T1": 0.9, "T2": 0.75, "T3": 0.55, "T4": 0.35}
VERIFY_FACTOR = {"ok": 100.0, "unverified": 40.0, "rejected": 0.0}


def _now(now=None):
    return now or datetime.datetime.now().astimezone()


def _parse_dt(value):
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.datetime.fromisoformat(text) if fmt is None else \
                datetime.datetime.strptime(text, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=_now().tzinfo)
            return dt
        except (ValueError, TypeError):
            continue
    return None


def deadline_info(end_at, now=None):
    """算剩余天数与文案。**后端算，前端只渲染**。"""
    now = _now(now)
    dt = _parse_dt(end_at)
    if not dt:
        return {"deadline_in_days": None, "deadline_label": "", "expired": False}
    seconds = (dt - now).total_seconds()
    days = int(math.floor(seconds / 86400.0))
    if seconds < 0:
        return {"deadline_in_days": days, "deadline_label": "已过期", "expired": True}
    if days == 0:
        hours = max(1, int(seconds // 3600))
        return {"deadline_in_days": 0, "deadline_label": "剩 %d 小时" % hours, "expired": False}
    if days == 1:
        return {"deadline_in_days": 1, "deadline_label": "还剩 1 天", "expired": False}
    if days <= 30:
        return {"deadline_in_days": days, "deadline_label": "还剩 %d 天" % days, "expired": False}
    return {"deadline_in_days": days, "deadline_label": "%d 天后截止" % days, "expired": False}


def _reward_score(amount):
    try:
        amount = float(amount or 0)
    except (TypeError, ValueError):
        return 0.0
    if amount <= 0:
        return 0.0
    return min(100.0, amount / 50.0 * 100.0)


def _urgency_score(info):
    if info.get("expired"):
        return 0.0
    days = info.get("deadline_in_days")
    if days is None:
        return 20.0
    if days <= 1:
        return 100.0
    if days <= 3:
        return 80.0
    if days <= 7:
        return 60.0
    if days <= 30:
        return 40.0
    return 20.0


def _threshold_score(amount):
    try:
        amount = float(amount or 0)
    except (TypeError, ValueError):
        amount = 0
    if amount <= 0:
        return 100.0
    if amount <= 100:
        return 80.0
    if amount <= 500:
        return 60.0
    if amount <= 2000:
        return 40.0
    return 20.0


def _certainty_score(verify_state, trust):
    base = VERIFY_FACTOR.get((verify_state or "unverified"), 40.0)
    return base * TRUST_FACTOR.get((trust or "T3"), 0.55)


def _freshness_score(created_at, now=None):
    now = _now(now)
    dt = _parse_dt(created_at)
    if not dt:
        return 30.0
    days = (now - dt).days
    if days <= 7:
        return 100.0
    if days <= 30:
        return 60.0
    return 30.0


def compute(deal, trust="T3", now=None):
    """输入一条 deal（dict 或 sqlite3.Row）+ 来源可信度，返回 (priority, 明细)。

    明细里带上 deadline_in_days / deadline_label，方便接口直接下发。
    """
    now = _now(now)
    get = deal.get if hasattr(deal, "get") else (lambda k, d=None: deal[k] if k in deal.keys() else d)

    info = deadline_info(get("end_at", ""), now)
    factors = {
        "reward": _reward_score(get("reward_amount", 0)),
        "urgency": _urgency_score(info),
        "threshold": _threshold_score(get("threshold_amount", 0)),
        "certainty": _certainty_score(get("verify_state", "unverified"), trust),
        "freshness": _freshness_score(get("created_at", ""), now),
    }
    score = sum(factors[k] * WEIGHTS[k] for k in WEIGHTS)
    if info.get("expired"):
        score = 0.0
    detail = {
        "factors": {k: round(v, 1) for k, v in factors.items()},
        "weights": WEIGHTS,
    }
    detail.update(info)
    return round(score, 1), detail
