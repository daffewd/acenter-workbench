# -*- coding: utf-8 -*-
"""情报采集 → 通知中枢：高分速递（P1-2）。

采集每轮会因去重/聚类产生少量「新簇」条目。这里只把其中相关度最高的
几条（默认 >= 0.8）合成**一张卡**投给通知中枢，而不是逐条推 —— 否则
热榜一轮就能刷出十几张。

去重键按「日期 + 本轮条目集合」生成：同一批条目重跑不会重复推，
不同轮次有新高分条目会各推一张；频率上限由通知中枢的
``events["ingest.high_score"]``（每小时 3 条 / 最小间隔 20 分钟）兜底。
"""
import hashlib
import json
import time
import urllib.request

EVENT_URL = "http://127.0.0.1:58990/api/notify/event"
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def emit(items, trigger="manual"):
    """items: [{title, source, url, score, cluster_id}]；返回 (ok, msg)。"""
    items = sorted((items or []), key=lambda x: float(x.get("score") or 0), reverse=True)[:5]
    if not items:
        return True, "无高分条目"
    today = time.strftime("%Y-%m-%d")
    keys = ",".join(str(it.get("cluster_id") or it.get("url") or it.get("title")) for it in items)
    key_hash = hashlib.sha1(keys.encode("utf-8")).hexdigest()[:12]
    body = "；".join("%s（相关度 %.0f%%）" % ((it.get("title") or "")[:60],
                                             float(it.get("score") or 0) * 100)
                   for it in items)
    payload = {
        "app": "ingest",
        "event": "ingest.high_score",
        "level": "info",
        "template": "intel_digest",
        "title": "情报高分速递 · %d 条" % len(items),
        "dedup_key": "ingest:high:%s:%s" % (today, key_hash),
        "data": {"items": items, "body": body[:400], "level": "info",
                 "trigger": trigger},
    }
    try:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(EVENT_URL, data=data, method="POST",
                                     headers={"Content-Type": "application/json; charset=utf-8"})
        with _opener.open(req, timeout=6) as resp:
            out = json.loads(resp.read().decode("utf-8") or "{}")
        return bool(out.get("ok")), out.get("msg") or out.get("error") or ""
    except Exception as exc:                                     # noqa: BLE001
        return False, "%s: %s" % (type(exc).__name__, exc)
