# -*- coding: utf-8 -*-
"""Ingest 相关度打分（可解释，公式与方案文档 2.7 一致）。

score = 0.35 * topic_match
      + 0.20 * source_trust
      + 0.20 * recency
      + 0.15 * actionability
      + 0.10 * novelty

每一项都单独返回，前端可以解释「为什么推这条」；不做不可解释的模型排序。
"""
from datetime import datetime, timezone

ACTIONS = ("截止", "报名", "到期", "面试", "发布", "开幕", "考试", "缴费",
           "预约", "提醒", "实施", "生效", "开考", "招标", "申购", "发售",
           "deadline", "apply", "launch", "release")

W_TOPIC, W_TRUST, W_RECENCY, W_ACTION, W_NOVELTY = 0.35, 0.20, 0.20, 0.15, 0.10


def _now(now=None):
    return now or datetime.now(timezone.utc)


def _parse(iso):
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def recency_score(published_at, fetched_at, now=None):
    """24h 内接近 1；72h 后快速衰减；无发布时间按抓取时间并降一档。"""
    now = _now(now)
    dt = _parse(published_at) or _parse(fetched_at)
    if dt is None:
        return 0.3
    hours = max(0.0, (now - dt).total_seconds() / 3600.0)
    if hours <= 6:
        return 1.0
    if hours <= 12:
        return 0.85
    if hours <= 24:
        return 0.7
    if hours <= 48:
        return 0.5
    if hours <= 72:
        return 0.3
    return 0.1


def actionability_score(text):
    low = (text or "").lower()
    if any(word in low for word in ACTIONS):
        return 0.85
    if "%" in low or "亿元" in low or "亿" in low:
        return 0.5
    return 0.35


def score_item(item, subscribed_topics, now=None):
    """返回打分组件与总分。subscribed_topics 为空时按「全部主题」处理。"""
    topics = item.get("topics") or []
    if subscribed_topics:
        matched = [t for t in topics if t in subscribed_topics]
        topic_match = 1.0 if matched else (0.35 if topics else 0.2)
    else:
        topic_match = 1.0 if topics else 0.2

    trust = float(item.get("credibility") or 0.6)
    recency = recency_score(item.get("published_at"), item.get("fetched_at"), now)
    action = actionability_score("%s %s" % (item.get("title"), item.get("summary")))
    novelty = 1.0 if item.get("cluster_new") else 0.15

    total = (W_TOPIC * topic_match + W_TRUST * trust + W_RECENCY * recency
             + W_ACTION * action + W_NOVELTY * novelty)
    return {
        "score": round(total, 3),
        "topic_match": round(topic_match, 3),
        "trust": round(trust, 3),
        "recency": round(recency, 3),
        "actionability": round(action, 3),
        "novelty": round(novelty, 3),
    }
