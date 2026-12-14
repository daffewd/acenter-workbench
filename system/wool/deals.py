# -*- coding: utf-8 -*-
"""羊毛条目领域层：CRUD + 状态机 + 草稿。

状态机（docs/wool_羊毛看板设计开发文档.md §3.2）：
    draft → verified → claimed → done
    任意 → expired / rejected
核实三态：ok / unverified / rejected（§3.3）。

铁律：
  * verify_state=unverified 的条目**不进概览 KPI**；
  * 打分与倒计时都在这里算好下发，前端零运算；
  * 状态推进写 audit_log。
"""
import json

import db
import scoring

STATUSES = ("draft", "verified", "claimed", "done", "expired", "rejected")
VERIFY_STATES = ("ok", "unverified", "rejected")
REWARD_TYPES = ("cash", "discount", "credit", "points", "token", "gift")
CHANNEL_KINDS = ("bank", "telecom", "ecom", "ai", "local", "other")
TRUSTS = ("T0", "T1", "T2", "T3", "T4")

# 允许人工直接改的字段（其余一律忽略）
EDITABLE = {
    "title", "channel_id", "category", "reward_type", "reward_amount", "reward_unit",
    "reward_desc", "threshold_amount", "eligibility", "start_at", "end_at", "code",
    "code_deadline_at", "claim_url", "evidence_url", "source_id", "verify_state",
    "verify_note", "status", "tags", "note", "sensitive",
}


class DealError(ValueError):
    """字段校验失败。"""


CURRENCY_SYMBOL = {
    "CNY": "¥", "元": "¥", "人民币": "¥", "RMB": "¥",
    "USD": "$", "美元": "$", "美金": "$",
    "HKD": "HK$", "港币": "HK$", "港元": "HK$",
    "TWD": "NT$", "新台币": "NT$",
    "EUR": "€", "欧元": "€",
    "GBP": "£", "英镑": "£",
}


def money_label(amount, unit="", reward_type=""):
    """把「金额 + 原单位」拼成给人看的字符串。**不折算汇率**。

    为什么要有这个函数：200000 token 不是 200000 块钱，前端写死「¥」就会把
    AI 订阅的额度显示成「¥200000」（卡片上真出现过）。原币种是什么就显示什么，
    折算由人自己决定，台账不替用户拍汇率。
    """
    try:
        n = float(amount or 0)
    except (TypeError, ValueError):
        n = 0.0
    unit = (unit or "").strip()
    if not n:
        return "—"
    if unit == "%":
        return "%g%%" % n
    if unit == "折":
        return "%g折" % n
    if unit.lower() in ("token", "tokens"):
        return "%g token" % n
    sym = CURRENCY_SYMBOL.get(unit) or CURRENCY_SYMBOL.get(unit.upper())
    if sym:
        return "%s%g" % (sym, n)
    if unit:
        return "%g %s" % (n, unit)
    return "%g" % n


def _row_to_dict(row, trust="T3"):
    d = dict(row) if row is not None else {}
    if not d:
        return d
    score, detail = scoring.compute(d, trust=trust)
    d["priority"] = score
    d["priority_detail"] = detail["factors"]
    d["deadline_in_days"] = detail.get("deadline_in_days")
    d["deadline_label"] = detail.get("deadline_label", "")
    d["expired"] = detail.get("expired", False)
    d["reward_label"] = money_label(d.get("reward_amount"), d.get("reward_unit"),
                                    d.get("reward_type"))
    return d


def _trust_of(conn, source_id):
    if not source_id:
        return "T3"
    row = conn.execute("SELECT trust FROM source WHERE id=?", (source_id,)).fetchone()
    return (row["trust"] if row else "T3") or "T3"


def _validate(payload, partial=False):
    out = {}
    for key, value in payload.items():
        if key not in EDITABLE:
            continue
        if key == "reward_amount" or key == "threshold_amount":
            try:
                value = float(value or 0)
            except (TypeError, ValueError):
                raise DealError("%s 必须是数字" % key)
            if value < 0:
                raise DealError("%s 不能为负" % key)
        elif key == "reward_type":
            value = str(value)
            if value not in REWARD_TYPES:
                raise DealError("reward_type 只能是 %s" % "/".join(REWARD_TYPES))
        elif key == "verify_state":
            value = str(value)
            if value not in VERIFY_STATES:
                raise DealError("verify_state 只能是 %s" % "/".join(VERIFY_STATES))
        elif key == "status":
            value = str(value)
            if value not in STATUSES:
                raise DealError("status 只能是 %s" % "/".join(STATUSES))
        elif key == "channel_id":
            value = int(value) if value not in (None, "") else None
        elif key == "source_id":
            value = int(value) if value not in (None, "") else None
        elif key == "sensitive":
            value = 1 if value else 0
        elif value is not None:
            value = str(value)
        out[key] = value

    # 核实通过必须留证据（§6.4 准入）
    if (not partial or "verify_state" in out) and out.get("verify_state") == "ok":
        evidence = out.get("evidence_url", payload.get("evidence_url", ""))
        note = out.get("verify_note", payload.get("verify_note", ""))
        if not (evidence or note):
            raise DealError("核实为 ok 必须给出 evidence_url 或 verify_note")
    if out.get("end_at") and out.get("start_at") and out["end_at"] < out["start_at"]:
        raise DealError("结束时间不能早于开始时间")
    return out


def _recompute(conn, deal_id):
    row = conn.execute("SELECT * FROM deal WHERE id=?", (deal_id,)).fetchone()
    if row is None:
        return None
    trust = _trust_of(conn, row["source_id"])
    score, _ = scoring.compute(row, trust=trust)
    conn.execute("UPDATE deal SET priority=? WHERE id=?", (score, deal_id))
    return score


def _touch(conn, deal_id):
    conn.execute("UPDATE deal SET updated_at=? WHERE id=?", (db.now_iso(), deal_id))


# ══════════════════════════════════════════════════════════════════════════════
# 查询
# ══════════════════════════════════════════════════════════════════════════════
def list_deals(conn, status=None, channel_kind=None, channel_id=None, category=None,
               reward_type=None, tag=None, verify_state=None, trust=None,
               q=None, deadline_before=None, sort="priority", limit=100, offset=0):
    where = ["d.deleted_at=''"]
    args = []
    if status:
        statuses = [s for s in str(status).split(",") if s]
        if statuses:
            where.append("d.status IN (%s)" % ",".join("?" * len(statuses)))
            args += statuses
    if channel_kind:
        where.append("c.kind=?")
        args.append(channel_kind)
    if channel_id:
        where.append("d.channel_id=?")
        args.append(int(channel_id))
    if category:
        where.append("d.category=?")
        args.append(category)
    if reward_type:
        where.append("d.reward_type=?")
        args.append(reward_type)
    if verify_state:
        where.append("d.verify_state=?")
        args.append(verify_state)
    if tag:
        where.append("d.tags LIKE ?")
        args.append("%" + tag + "%")
    if trust:
        where.append("s.trust=?")
        args.append(trust)
    if deadline_before:
        where.append("d.end_at<>'' AND d.end_at<=?")
        args.append(deadline_before)
    if q:
        where.append("(d.title LIKE ? OR d.reward_desc LIKE ? OR d.tags LIKE ? OR d.note LIKE ?)")
        args += ["%%%s%%" % q] * 4

    sql = ("SELECT d.*, c.name AS channel_name, c.kind AS channel_kind, "
           "s.trust AS source_trust, s.name AS source_name "
           "FROM deal d LEFT JOIN channel c ON c.id=d.channel_id "
           "LEFT JOIN source s ON s.id=d.source_id "
           "WHERE %s" % " AND ".join(where))
    order = {
        "priority": "d.priority DESC, d.end_at ASC",
        "end_at": "CASE WHEN d.end_at='' THEN 1 ELSE 0 END, d.end_at ASC",
        "amount": "d.reward_amount DESC",
        "updated": "d.updated_at DESC",
    }.get(sort, "d.priority DESC, d.end_at ASC")
    sql += " ORDER BY %s LIMIT ? OFFSET ?" % order
    args += [int(limit), int(offset)]
    rows = conn.execute(sql, args).fetchall()
    items = []
    for row in rows:
        d = _row_to_dict(row, trust=row["source_trust"] or "T3")
        d["channel"] = {"id": row["channel_id"], "name": row["channel_name"] or "",
                        "kind": row["channel_kind"] or "other"}
        d["source"] = {"id": row["source_id"], "name": row["source_name"] or "",
                       "trust": row["source_trust"] or "T3"}
        items.append(d)
    total = conn.execute("SELECT COUNT(*) FROM deal d LEFT JOIN source s ON s.id=d.source_id "
                         "WHERE %s" % " AND ".join(where), args[:-2]).fetchone()[0]
    return items, total


def get_deal(conn, deal_id):
    row = conn.execute(
        "SELECT d.*, c.name AS channel_name, c.kind AS channel_kind, "
        "s.trust AS source_trust, s.name AS source_name "
        "FROM deal d LEFT JOIN channel c ON c.id=d.channel_id "
        "LEFT JOIN source s ON s.id=d.source_id WHERE d.id=?", (deal_id,)).fetchone()
    if row is None:
        return None
    d = _row_to_dict(row, trust=row["source_trust"] or "T3")
    d["channel"] = {"id": row["channel_id"], "name": row["channel_name"] or "",
                    "kind": row["channel_kind"] or "other"}
    d["source"] = {"id": row["source_id"], "name": row["source_name"] or "",
                   "trust": row["source_trust"] or "T3"}
    d["actions"] = [dict(r) for r in conn.execute(
        "SELECT * FROM action WHERE deal_id=? ORDER BY happened_at DESC", (deal_id,)).fetchall()]
    d["reminders"] = [dict(r) for r in conn.execute(
        "SELECT * FROM reminder WHERE deal_id=? ORDER BY remind_at", (deal_id,)).fetchall()]
    return d


# ══════════════════════════════════════════════════════════════════════════════
# 写入
# ══════════════════════════════════════════════════════════════════════════════
def create_deal(conn, payload):
    data = _validate(payload)
    if not (data.get("title") or "").strip():
        raise DealError("标题不能为空")
    now = db.now_iso()
    cur = conn.execute(
        """INSERT INTO deal(title, channel_id, category, reward_type, reward_amount, reward_unit,
             reward_desc, threshold_amount, eligibility, start_at, end_at, code, code_deadline_at,
             claim_url, evidence_url, source_id, verify_state, verify_note, status, tags, note,
             sensitive, created_at, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (data.get("title", "").strip(), data.get("channel_id"), data.get("category", ""),
         data.get("reward_type", "cash"), data.get("reward_amount", 0.0),
         data.get("reward_unit", "元"), data.get("reward_desc", ""),
         data.get("threshold_amount", 0.0), data.get("eligibility", ""),
         data.get("start_at", ""), data.get("end_at", ""), data.get("code", ""),
         data.get("code_deadline_at", ""), data.get("claim_url", ""), data.get("evidence_url", ""),
         data.get("source_id"), data.get("verify_state", "unverified"),
         data.get("verify_note", ""), data.get("status", "draft"), data.get("tags", ""),
         data.get("note", ""), data.get("sensitive", 0), now, now))
    deal_id = cur.lastrowid
    _recompute(conn, deal_id)
    db.audit(conn, "create", deal_id, data.get("title", ""))
    return deal_id


def update_deal(conn, deal_id, payload):
    row = conn.execute("SELECT * FROM deal WHERE id=?", (deal_id,)).fetchone()
    if row is None:
        return False
    data = _validate(payload, partial=True)
    if not data:
        return False
    sets = ", ".join("%s=?" % k for k in data)
    conn.execute("UPDATE deal SET %s, updated_at=? WHERE id=?" % sets,
                 list(data.values()) + [db.now_iso(), deal_id])
    _recompute(conn, deal_id)
    db.audit(conn, "update", deal_id, ",".join(data.keys()))
    return True


def verify_deal(conn, deal_id, state, evidence_url=None, verify_note=None):
    """核实：ok 必须有证据。状态同步推进到 verified / rejected。"""
    if state not in VERIFY_STATES:
        raise DealError("verify_state 只能是 %s" % "/".join(VERIFY_STATES))
    row = conn.execute("SELECT * FROM deal WHERE id=?", (deal_id,)).fetchone()
    if row is None:
        return False
    evidence = (evidence_url or row["evidence_url"] or "").strip()
    note = (verify_note or row["verify_note"] or "").strip()
    if state == "ok" and not (evidence or note):
        raise DealError("核实为 ok 必须给出 evidence_url 或 verify_note")
    new_status = row["status"]
    if state == "ok" and new_status == "draft":
        new_status = "verified"
    elif state == "rejected":
        new_status = "rejected"
    conn.execute("UPDATE deal SET verify_state=?, evidence_url=?, verify_note=?, status=?,"
                 " updated_at=? WHERE id=?",
                 (state, evidence, note, new_status, db.now_iso(), deal_id))
    _recompute(conn, deal_id)
    db.audit(conn, "verify", deal_id, "%s %s" % (state, note or evidence))
    return True


def claim_deal(conn, deal_id, note=""):
    row = conn.execute("SELECT * FROM deal WHERE id=?", (deal_id,)).fetchone()
    if row is None:
        return False
    if row["verify_state"] != "ok":
        raise DealError("未核实的条目不能标记为已参与")
    now = db.now_iso()
    conn.execute("UPDATE deal SET status='claimed', claimed_at=?, updated_at=? WHERE id=?",
                 (now, now, deal_id))
    conn.execute("INSERT INTO action(deal_id, kind, amount, happened_at, note, created_at)"
                 " VALUES(?,?,?,?,?,?)", (deal_id, "claim", 0.0, now, note, now))
    _recompute(conn, deal_id)
    db.audit(conn, "claim", deal_id, note)
    return True


def confirm_deal(conn, deal_id, amount=0.0, happened_at=None, note=""):
    """确认到账：写 ledger 流水，状态 → done。"""
    row = conn.execute("SELECT * FROM deal WHERE id=?", (deal_id,)).fetchone()
    if row is None:
        return False
    try:
        amount = float(amount or 0)
    except (TypeError, ValueError):
        raise DealError("金额必须是数字")
    if amount < 0:
        raise DealError("金额不能为负")
    now = db.now_iso()
    conn.execute("UPDATE deal SET status='done', done_at=?, updated_at=? WHERE id=?",
                 (now, now, deal_id))
    conn.execute("INSERT INTO action(deal_id, kind, amount, happened_at, note, created_at)"
                 " VALUES(?,?,?,?,?,?)", (deal_id, "ledger", amount, happened_at or now, note, now))
    _recompute(conn, deal_id)
    db.audit(conn, "confirm", deal_id, "%s %s" % (amount, note))
    return True


def soft_delete(conn, deal_id):
    now = db.now_iso()
    conn.execute("UPDATE deal SET deleted_at=?, updated_at=? WHERE id=?", (now, now, deal_id))
    db.audit(conn, "delete", deal_id, "")
    return True


def restore(conn, deal_id):
    conn.execute("UPDATE deal SET deleted_at='', updated_at=? WHERE id=?", (db.now_iso(), deal_id))
    db.audit(conn, "restore", deal_id, "")
    return True


# ══════════════════════════════════════════════════════════════════════════════
# 渠道 / 来源
# ══════════════════════════════════════════════════════════════════════════════
def list_channels(conn):
    rows = conn.execute(
        "SELECT c.*, (SELECT COUNT(*) FROM deal d WHERE d.channel_id=c.id AND d.deleted_at='') "
        "AS deal_count FROM channel c ORDER BY c.kind, c.id").fetchall()
    return [dict(r) for r in rows]


def create_channel(conn, name, kind="other", alias="", note=""):
    if kind not in CHANNEL_KINDS:
        raise DealError("kind 只能是 %s" % "/".join(CHANNEL_KINDS))
    name = (name or "").strip()
    if not name:
        raise DealError("渠道名不能为空")
    now = db.now_iso()
    try:
        cur = conn.execute("INSERT INTO channel(name, kind, alias, note, builtin, created_at,"
                           " updated_at) VALUES(?,?,?,?,0,?,?)", (name, kind, alias, note, now, now))
    except Exception:
        raise DealError("渠道名已存在")
    return cur.lastrowid


def update_channel(conn, channel_id, payload):
    name = (payload.get("name") or "").strip()
    kind = payload.get("kind") or "other"
    if kind not in CHANNEL_KINDS:
        raise DealError("kind 只能是 %s" % "/".join(CHANNEL_KINDS))
    if not name:
        raise DealError("渠道名不能为空")
    conn.execute("UPDATE channel SET name=?, kind=?, alias=?, note=?, updated_at=? WHERE id=?",
                 (name, kind, payload.get("alias", ""), payload.get("note", ""),
                  db.now_iso(), channel_id))
    return True


def list_sources(conn):
    rows = conn.execute(
        "SELECT s.*, (SELECT COUNT(*) FROM deal d WHERE d.source_id=s.id AND d.deleted_at='') "
        "AS deal_count FROM source s ORDER BY s.id DESC").fetchall()
    return [dict(r) for r in rows]


def create_source(conn, name, url="", trust="T3", note=""):
    trust = (trust or "T3").upper()
    if trust not in TRUSTS:
        raise DealError("trust 只能是 %s" % "/".join(TRUSTS))
    cur = conn.execute("INSERT INTO source(name, url, trust, note, created_at) VALUES(?,?,?,?,?)",
                       (name, url, trust, note, db.now_iso()))
    return cur.lastrowid


# ══════════════════════════════════════════════════════════════════════════════
# 草稿
# ══════════════════════════════════════════════════════════════════════════════
def save_mail_hit(conn, source, mail):
    """记一封命中的邮件（去重：source+source_id 唯一）。返回 mail_hit id。"""
    row = conn.execute("SELECT id FROM mail_hit WHERE source=? AND source_id=?",
                       (source, str(mail.get("source_id")))).fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        "INSERT INTO mail_hit(source, source_id, from_addr, from_name, subject, sent_at, link,"
        " snippet, body, fetched_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (source, str(mail.get("source_id")), mail.get("from_addr", ""), mail.get("from_name", ""),
         mail.get("subject", ""), mail.get("date", ""), mail.get("link", ""),
         mail.get("snippet", ""), (mail.get("body") or "")[:20000], db.now_iso()))
    return cur.lastrowid


def save_draft(conn, payload, origin="mail", mail_hit_id=None, raw=""):
    """存一条草稿。**同一条羊毛在多封邮件里重复出现时只留一条**。

    每日简报会反复提到同一项（昨天说过的今天再说），不去重的话用户要审几百条重复。
    去重键 = 标题 + 官方链接（链接缺失时退回标题 + 渠道）。
    """
    title = str(payload.get("title") or "").strip()
    url = str(payload.get("claim_url") or "").strip()
    channel = str(payload.get("channel_hint") or "").strip()
    if title:
        rows = conn.execute(
            "SELECT id, payload FROM draft WHERE promoted=0").fetchall()
        for row in rows:
            try:
                old = json.loads(row["payload"] or "{}")
            except Exception:
                continue
            if str(old.get("title") or "").strip() != title:
                continue
            old_url = str(old.get("claim_url") or "").strip()
            old_channel = str(old.get("channel_hint") or "").strip()
            # 有链接就按链接判（同一活动页就是同一件事），没链接才退化到「标题+渠道」
            if old_url and url:
                same = old_url == url
            elif not old_url and not url:
                same = old_channel == channel and old_channel != ""
            else:
                same = False
            if same:
                # 同一件事在更晚的简报里可能改了截止时间 → 取更新的那条信息
                old_end = str(old.get("end_at") or "")
                new_end = str(payload.get("end_at") or "")
                if new_end and (not old_end or new_end > old_end):
                    merged = {**old, **payload}
                    conn.execute("UPDATE draft SET payload=?, confidence=? WHERE id=?",
                                 (json.dumps(merged, ensure_ascii=False),
                                  max(float(old.get("confidence") or 0),
                                      float(payload.get("confidence") or 0)),
                                  row["id"]))
                return row["id"]          # 已有同一条草稿，直接复用
    try:
        confidence = float(payload.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    cur = conn.execute(
        "INSERT INTO draft(mail_hit_id, origin, raw, payload, confidence, created_at)"
        " VALUES(?,?,?,?,?,?)",
        (mail_hit_id, origin, raw[:4000], json.dumps(payload, ensure_ascii=False),
         confidence, db.now_iso()))
    return cur.lastrowid


def list_drafts(conn, limit=100):
    rows = conn.execute(
        "SELECT d.*, m.subject AS mail_subject, m.from_addr AS mail_from, m.link AS mail_link,"
        " m.snippet AS mail_snippet FROM draft d LEFT JOIN mail_hit m ON m.id=d.mail_hit_id "
        "WHERE d.promoted=0 ORDER BY d.id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        try:
            item["payload"] = json.loads(item.get("payload") or "{}")
        except Exception:
            item["payload"] = {}
        payload = item["payload"]
        payload["reward_label"] = money_label(payload.get("reward_amount"),
                                               payload.get("reward_unit"),
                                               payload.get("reward_type"))
        out.append(item)
    return out


def promote_draft(conn, draft_id, payload=None):
    """草稿 → 正式条目。人工确认动作。"""
    row = conn.execute("SELECT * FROM draft WHERE id=?", (draft_id,)).fetchone()
    if row is None:
        return None
    try:
        stored = json.loads(row["payload"] or "{}")
    except Exception:
        stored = {}
    merged = {**stored, **(payload or {})}
    channel_id = merged.get("channel_id")
    if not channel_id and merged.get("channel_hint"):
        name = merged["channel_hint"]
        ch = conn.execute("SELECT id FROM channel WHERE lower(name)=lower(?)", (name,)).fetchone()
        if ch:
            channel_id = ch["id"]
        else:
            kind = merged.get("channel_kind") or "other"
            if kind not in CHANNEL_KINDS:
                kind = "other"
            channel_id = create_channel(conn, name, kind)
    merged["channel_id"] = channel_id
    merged.setdefault("verify_state", "unverified")
    merged.setdefault("status", "draft")
    deal_id = create_deal(conn, merged)
    conn.execute("UPDATE draft SET promoted=1, deal_id=? WHERE id=?", (deal_id, draft_id))
    if row["mail_hit_id"]:
        conn.execute("UPDATE mail_hit SET deal_id=? WHERE id=?", (deal_id, row["mail_hit_id"]))
    db.audit(conn, "promote", draft_id, "→ deal %s" % deal_id)
    return deal_id


def reject_draft(conn, draft_id, note=""):
    conn.execute("UPDATE draft SET promoted=1, raw=raw||? WHERE id=?", ("\n[已忽略] " + note, draft_id))
    db.audit(conn, "reject_draft", draft_id, note)
    return True


# ══════════════════════════════════════════════════════════════════════════════
# 流水
# ══════════════════════════════════════════════════════════════════════════════
def list_actions(conn, date_from=None, date_to=None, channel_id=None, limit=500):
    sql = ("SELECT a.*, d.title, d.reward_type, c.name AS channel_name, c.kind AS channel_kind "
           "FROM action a JOIN deal d ON d.id=a.deal_id "
           "LEFT JOIN channel c ON c.id=d.channel_id WHERE 1=1")
    args = []
    if date_from:
        sql += " AND a.happened_at>=?"
        args.append(date_from)
    if date_to:
        sql += " AND a.happened_at<=?"
        args.append(date_to)
    if channel_id:
        sql += " AND d.channel_id=?"
        args.append(int(channel_id))
    sql += " ORDER BY a.happened_at DESC, a.id DESC LIMIT ?"
    args.append(int(limit))
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def update_action(conn, action_id, amount=None, note=None):
    row = conn.execute("SELECT * FROM action WHERE id=?", (action_id,)).fetchone()
    if row is None:
        return False
    new_amount = row["amount"]
    if amount is not None:
        try:
            new_amount = float(amount)
        except (TypeError, ValueError):
            raise DealError("金额必须是数字")
        if new_amount < 0:
            raise DealError("金额不能为负")
    new_note = row["note"] if note is None else str(note)
    conn.execute("UPDATE action SET amount=?, note=? WHERE id=?", (new_amount, new_note, action_id))
    db.audit(conn, "action_update", action_id,
             "%s→%s %s" % (row["amount"], new_amount, new_note))
    return True
