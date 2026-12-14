# -*- coding: utf-8 -*-
"""到期扫描 + 提醒投递。

分工沿用工作台约定（照抄 todo/ingest/ops 的做法）：
  * 子应用只负责「发现什么值得提醒」，**推不推、什么时候推、限流免打扰**全交给
    主进程通知中枢（POST /api/notify/event）；
  * 本机 urllib 会读 HTTP_PROXY，127.0.0.1 会被劫持 → 必须空 ProxyHandler；
  * 投递 3 秒超时 + 异常全吞，不能让扫描失败。
"""
import datetime
import json
import threading
import urllib.request

import db
import scoring

EVENT_URL = "http://127.0.0.1:58990/api/notify/event"
TIMEOUT = 3.0
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 提前几天提醒（可配置）
LEAD_DAYS = (3, 1)
_scan_lock = threading.Lock()


def emit(event, template, data, title="", level="info", dedup_key=""):
    payload = {"app": "wool", "event": event, "level": level, "template": template,
               "data": data or {}, "dedup_key": dedup_key, "title": title}
    try:
        req = urllib.request.Request(
            EVENT_URL, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        with _opener.open(req, timeout=TIMEOUT) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def scan(conn, notify=True, lead_days=None):
    """扫描到期条目：生成提醒 + 置过期。返回统计。"""
    if not _scan_lock.acquire(blocking=False):
        return {"skipped": True, "reason": "已有扫描在跑"}
    try:
        now = datetime.datetime.now().astimezone()
        leads = tuple(lead_days or LEAD_DAYS)
        created = []
        expired = 0

        # 1) 已过期的置 expired（不删除，历史收益还要用）
        rows = conn.execute(
            "SELECT id, title FROM deal WHERE deleted_at='' AND end_at<>'' AND end_at<? "
            "AND status IN ('draft','verified','claimed')", (now.isoformat(),)).fetchall()
        for row in rows:
            conn.execute("UPDATE deal SET status='expired', updated_at=? WHERE id=?",
                         (db.now_iso(), row["id"]))
            expired += 1

        # 2) 临近截止的生成提醒
        for lead in leads:
            horizon = (now + datetime.timedelta(days=lead)).isoformat()
            rows = conn.execute(
                "SELECT d.id, d.title, d.end_at, d.claim_url, d.reward_amount, d.reward_type, "
                "c.name AS channel_name FROM deal d LEFT JOIN channel c ON c.id=d.channel_id "
                "WHERE d.deleted_at='' AND d.end_at<>'' AND d.end_at>=? AND d.end_at<=? "
                "AND d.status IN ('draft','verified','claimed') AND d.verify_state='ok'",
                (now.isoformat(), horizon)).fetchall()
            for row in rows:
                exist = conn.execute(
                    "SELECT id FROM reminder WHERE deal_id=? AND kind='deadline' AND days_left=?",
                    (row["id"], lead)).fetchone()
                if exist:
                    continue
                remind_at = (now + datetime.timedelta(hours=1)).isoformat()
                cur = conn.execute(
                    "INSERT INTO reminder(deal_id, kind, remind_at, days_left, done, created_at)"
                    " VALUES(?,'deadline',?,?,0,?)", (row["id"], remind_at, lead, db.now_iso()))
                created.append({"reminder_id": cur.lastrowid, "deal": dict(row), "days_left": lead})

        # 3) 投递通知（只推新建的提醒）
        pushed = 0
        if notify:
            for item in created:
                deal = item["deal"]
                info = scoring.deadline_info(deal["end_at"])
                ok = emit(
                    "wool.deal_expiring", "wool_deal_expiring",
                    {"deal_id": deal["id"], "title": deal["title"],
                     "days_left": item["days_left"], "channel": deal["channel_name"] or "",
                     "reward_amount": deal["reward_amount"], "reward_type": deal["reward_type"],
                     "url": deal["claim_url"] or "", "deadline_label": info.get("deadline_label", "")},
                    title="「%s」还剩 %d 天" % (deal["title"], item["days_left"]),
                    level="info",
                    dedup_key="wool:expiring:%s:%d" % (deal["id"], item["days_left"]))
                if ok:
                    pushed += 1
        return {"skipped": False, "expired": expired, "reminders": len(created), "pushed": pushed}
    finally:
        _scan_lock.release()
