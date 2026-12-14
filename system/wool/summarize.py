# -*- coding: utf-8 -*-
"""概览聚合 —— 唯一口径（前端只渲染，不做统计）。

口径（docs/wool_羊毛看板设计开发文档.md §4 FR-01）：
  * 本月已到账收益 = Σ action.amount where kind='ledger' 且 deal.verify_state='ok'
  * 未核实条目**不进**收益与「可参与」统计（§3.3 铁律）
  * 没有上月数据就写「—」，不写 0
"""
import datetime

import deals


def _month_bounds(month):
    if not month:
        today = datetime.date.today()
        month = today.strftime("%Y-%m")
    try:
        year, mon = [int(x) for x in month.split("-")[:2]]
        start = datetime.date(year, mon, 1)
    except Exception:
        today = datetime.date.today()
        year, mon = today.year, today.month
        month = today.strftime("%Y-%m")
        start = datetime.date(year, mon, 1)
    if mon == 12:
        end = datetime.date(year + 1, 1, 1)
        prev_start = datetime.date(year, 12, 1)
    else:
        end = datetime.date(year, mon + 1, 1)
        prev_start = datetime.date(year - 1, 12, 1) if mon == 1 else datetime.date(year, mon - 1, 1)
    return month, start.isoformat(), end.isoformat(), prev_start.isoformat()


def _earned(conn, date_from, date_to):
    row = conn.execute(
        "SELECT COALESCE(SUM(a.amount),0) AS total, COUNT(*) AS cnt FROM action a "
        "JOIN deal d ON d.id=a.deal_id "
        "WHERE a.kind='ledger' AND d.deleted_at='' AND d.verify_state='ok' "
        "AND a.happened_at>=? AND a.happened_at<?",
        (date_from, date_to)).fetchone()
    return float(row["total"] or 0), int(row["cnt"] or 0)


def summary(conn, month=None):
    month, start, end, prev_start = _month_bounds(month)
    now = datetime.datetime.now().astimezone()

    earned, count = _earned(conn, start, end)
    prev_earned, prev_count = _earned(conn, prev_start, start)

    open_row = conn.execute(
        "SELECT COUNT(*) FROM deal WHERE deleted_at='' AND status IN ('verified','claimed') "
        "AND verify_state='ok'").fetchone()
    pending_row = conn.execute(
        "SELECT COUNT(*) FROM deal WHERE deleted_at='' AND verify_state='unverified' "
        "AND status NOT IN ('rejected')").fetchone()
    active_row = conn.execute(
        "SELECT COUNT(*) FROM deal WHERE deleted_at='' AND status IN ('draft','verified','claimed')"
    ).fetchone()

    soon = conn.execute(
        "SELECT d.*, c.name AS channel_name, c.kind AS channel_kind, s.trust AS source_trust "
        "FROM deal d LEFT JOIN channel c ON c.id=d.channel_id LEFT JOIN source s ON s.id=d.source_id "
        "WHERE d.deleted_at='' AND d.end_at<>'' AND d.end_at>=? AND d.end_at<=? "
        "AND d.status IN ('draft','verified','claimed') ORDER BY d.end_at ASC LIMIT 20",
        (now.isoformat(), (now + datetime.timedelta(days=3)).isoformat())).fetchall()

    by_kind = conn.execute(
        "SELECT COALESCE(c.kind,'other') AS kind, COALESCE(SUM(a.amount),0) AS total, "
        "COUNT(*) AS cnt FROM action a JOIN deal d ON d.id=a.deal_id "
        "LEFT JOIN channel c ON c.id=d.channel_id "
        "WHERE a.kind='ledger' AND d.deleted_at='' AND d.verify_state='ok' "
        "AND a.happened_at>=? AND a.happened_at<? "
        "GROUP BY COALESCE(c.kind,'other') ORDER BY total DESC", (start, end)).fetchall()

    top = conn.execute(
        "SELECT d.*, c.name AS channel_name, c.kind AS channel_kind, s.trust AS source_trust "
        "FROM deal d LEFT JOIN channel c ON c.id=d.channel_id LEFT JOIN source s ON s.id=d.source_id "
        "WHERE d.deleted_at='' AND d.status='verified' AND d.verify_state='ok' "
        "ORDER BY d.priority DESC LIMIT 5").fetchall()

    draft_row = conn.execute("SELECT COUNT(*) FROM draft WHERE promoted=0").fetchone()
    mail_row = conn.execute("SELECT COUNT(*) FROM mail_hit").fetchone()

    import scoring
    top_items = []
    for row in top:
        d = dict(row)
        score, detail = scoring.compute(d, trust=row["source_trust"] or "T3")
        d["priority"] = score
        d["deadline_label"] = detail.get("deadline_label", "")
        d["deadline_in_days"] = detail.get("deadline_in_days")
        d["channel"] = {"name": row["channel_name"] or "", "kind": row["channel_kind"] or "other"}
        d["reward_label"] = deals.money_label(d.get("reward_amount"), d.get("reward_unit"),
                                              d.get("reward_type"))
        top_items.append(d)

    return {
        "month": month,
        "as_of": now.isoformat(),
        "earned": round(earned, 2),
        "earned_count": count,
        "prev_earned": round(prev_earned, 2),
        "prev_count": prev_count,
        "has_prev": prev_count > 0,
        "open_count": int(open_row[0] or 0),
        "pending_verify": int(pending_row[0] or 0),
        "active_count": int(active_row[0] or 0),
        "draft_count": int(draft_row[0] or 0),
        "mail_count": int(mail_row[0] or 0),
        "expiring": [{
            "id": r["id"], "title": r["title"], "end_at": r["end_at"],
            "deadline_label": scoring.deadline_info(r["end_at"])["deadline_label"],
            "deadline_in_days": scoring.deadline_info(r["end_at"])["deadline_in_days"],
            "reward_amount": r["reward_amount"], "reward_type": r["reward_type"],
            "reward_unit": r["reward_unit"],
            "reward_label": deals.money_label(r["reward_amount"], r["reward_unit"],
                                              r["reward_type"]),
            "channel": {"name": r["channel_name"] or "", "kind": r["channel_kind"] or "other"},
        } for r in soon],
        "by_kind": [{"kind": r["kind"], "total": round(float(r["total"] or 0), 2),
                     "count": int(r["cnt"] or 0)} for r in by_kind],
        "top": top_items,
    }
