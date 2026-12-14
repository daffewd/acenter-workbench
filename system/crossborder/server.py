#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨境中心（:58026）

承载「香港身份 / 跨境银行 / 海外配置 / 政策情报 / 网络资产」的跟踪，不是代办器：
- 只记录阶段、材料齐全状态、预约、费用、政策证据、网络资产；
- 不接收/不生成/不代交任何材料，不提供开户、换汇、汇款、提交申请接口；
- 政策结论必须引 T0/T1 官方来源，社媒线索只能停在 lead。

纯标准库，零第三方依赖。数据：data/crossborder.db（WAL）。
"""
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(ROOT, "data", "crossborder.db")
STATIC_DIR = os.path.join(ROOT, "static")
HOST = "127.0.0.1"
PORT = 58026
TZ = timezone(timedelta(hours=8))

DOC_STATUS = ("missing", "collected", "verified", "expired")
CASE_STATUS = ("draft", "researching", "eligibility_checked", "materials_in_progress",
               "ready_for_user_action", "submitted_by_user", "pending_decision",
               "approved", "rejected", "active", "renewal_due", "closed")
PROVIDER_TYPES = ("gov", "bank", "broker", "advisor", "agent", "insurer")
POLICY_TIERS = ("T0", "T1", "T2", "T3", "T4")
POLICY_STATUS = ("lead", "verified", "disputed", "stale")
ASSET_KINDS = ("sim", "esim", "fixed_exit", "proxy", "dns", "backup_line")
ASSET_STATUS = ("active", "expiring", "suspended", "retired")

# 阶段模板：(key, 名称)。后三段之后的动作只能由用户本人确认。
TEMPLATES = {
    "hk_residency": [
        ("eligibility", "资格初筛"),
        ("path_compare", "路径对比"),
        ("materials", "材料清单"),
        ("submit_by_user", "用户自行提交"),
        ("pending", "等待审批"),
        ("activate", "签证激活"),
        ("renewal", "续签与永居"),
    ],
    "hk_bank": [
        ("precheck", "开户前置"),
        ("shortlist", "候选银行"),
        ("appointment", "预约"),
        ("kyc_by_user", "本人完成 KYC"),
        ("active", "账户启用"),
        ("maintenance", "账户维护"),
    ],
}
# Agent 只能自动推进到「材料准备完成」；之后必须由用户本人操作并手动标记。
AGENT_ALLOWED = {
    "hk_residency": {"eligibility", "path_compare", "materials"},
    "hk_bank": {"precheck", "shortlist"},
}
TARGET_GROUPS = {
    "hk_gov": ["https://www.immd.gov.hk/", "https://www.gov.hk/"],
    "hk_bank": ["https://www.hsbc.com.hk/", "https://www.bochk.com/", "https://www.sc.com/hk/"],
    "tax": ["https://www.ird.gov.hk/"],
    "media": ["https://www.google.com/"],
}

_lock = threading.Lock()


def now_iso():
    return datetime.now(TZ).isoformat(timespec="seconds")


def today():
    return datetime.now(TZ).date().isoformat()


def connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS cb_case (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  jurisdiction TEXT NOT NULL DEFAULT 'HK',
  path TEXT DEFAULT '',
  title TEXT NOT NULL,
  template TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'draft',
  target_date TEXT,
  risk_level TEXT DEFAULT 'normal',
  note TEXT DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cb_stage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cb_case(id) ON DELETE CASCADE,
  key TEXT NOT NULL,
  name TEXT NOT NULL,
  order_no INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'todo',
  planned_at TEXT,
  done_at TEXT,
  actor TEXT DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_stage ON cb_stage(case_id, key);
CREATE TABLE IF NOT EXISTS cb_document (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cb_case(id) ON DELETE CASCADE,
  stage_key TEXT DEFAULT '',
  doc_type TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'missing',
  expires_on TEXT,
  vault_ref TEXT DEFAULT '',
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cb_appointment (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cb_case(id) ON DELETE CASCADE,
  provider_id INTEGER,
  kind TEXT NOT NULL,
  scheduled_at TEXT NOT NULL,
  location TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'planned',
  result TEXT DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cb_provider (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  type TEXT NOT NULL,
  jurisdiction TEXT DEFAULT '',
  license_no TEXT DEFAULT '',
  license_source_url TEXT DEFAULT '',
  verified_at TEXT,
  tier TEXT DEFAULT 'T2',
  risk_flags TEXT DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cb_cost (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cb_case(id) ON DELETE CASCADE,
  item TEXT NOT NULL,
  currency TEXT NOT NULL DEFAULT 'HKD',
  amount REAL NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'planned',
  paid_at TEXT,
  receipt_ref TEXT DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cb_policy_event (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  jurisdiction TEXT NOT NULL DEFAULT 'HK',
  topic TEXT NOT NULL,
  source_tier TEXT NOT NULL DEFAULT 'T4',
  source_url TEXT NOT NULL,
  official INTEGER NOT NULL DEFAULT 0,
  published_at TEXT,
  fetched_at TEXT NOT NULL,
  claim TEXT NOT NULL,
  effective_at TEXT,
  expires_at TEXT,
  status TEXT NOT NULL DEFAULT 'lead',
  diff TEXT DEFAULT '',
  note TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS cb_network_asset (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  provider TEXT DEFAULT '',
  jurisdiction TEXT DEFAULT '',
  identifier_tail TEXT DEFAULT '',
  plan TEXT DEFAULT '',
  cost REAL DEFAULT 0,
  currency TEXT DEFAULT 'CNY',
  renewal_on TEXT,
  bound_services TEXT DEFAULT '',
  compliant_exit INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'active',
  note TEXT DEFAULT '',
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cb_network_check (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  asset_id INTEGER,
  target_group TEXT NOT NULL,
  target_url TEXT NOT NULL,
  method TEXT NOT NULL DEFAULT 'head',
  ok INTEGER NOT NULL DEFAULT 0,
  latency_ms INTEGER DEFAULT 0,
  status_code INTEGER DEFAULT 0,
  dns_ok INTEGER NOT NULL DEFAULT 1,
  checked_at TEXT NOT NULL,
  error TEXT DEFAULT ''
);
"""


def init_db():
    with connect() as conn:
        conn.executescript(SCHEMA)
    print("[crossborder] db ready:", DB_PATH)


def bad(msg, code=400):
    return code, {"ok": False, "msg": msg}


def rows(cur):
    return [dict(r) for r in cur.fetchall()]


def clean_str(v, max_len=200):
    if v is None:
        return ""
    return str(v).strip()[:max_len]


# ---------------------------------------------------------------- 案件
def case_list(qs):
    where, args = [], []
    if qs.get("kind"):
        where.append("kind=?")
        args.append(qs["kind"])
    if qs.get("status"):
        where.append("status=?")
        args.append(qs["status"])
    sql = "SELECT * FROM cb_case"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC"
    with connect() as conn:
        items = rows(conn.execute(sql, args))
        for c in items:
            st = rows(conn.execute(
                "SELECT key,name,order_no,status,done_at FROM cb_stage WHERE case_id=? ORDER BY order_no",
                (c["id"],)))
            c["stages"] = st
            total = len(st) or 1
            done = sum(1 for s in st if s["status"] == "done")
            c["progress"] = int(round(done * 100 / total))
            c["current_stage"] = next((s["name"] for s in st if s["status"] == "doing"), "")
    return 200, {"ok": True, "items": items}


def case_detail(cid):
    with connect() as conn:
        c = conn.execute("SELECT * FROM cb_case WHERE id=?", (cid,)).fetchone()
        if not c:
            return bad("案件不存在", 404)
        out = dict(c)
        out["stages"] = rows(conn.execute(
            "SELECT * FROM cb_stage WHERE case_id=? ORDER BY order_no", (cid,)))
        out["documents"] = rows(conn.execute(
            "SELECT * FROM cb_document WHERE case_id=? ORDER BY id", (cid,)))
        out["appointments"] = rows(conn.execute(
            "SELECT * FROM cb_appointment WHERE case_id=? ORDER BY scheduled_at", (cid,)))
        out["costs"] = rows(conn.execute(
            "SELECT * FROM cb_cost WHERE case_id=? ORDER BY id", (cid,)))
    return 200, {"ok": True, "item": out}


def case_create(body):
    title = clean_str(body.get("title"), 120)
    kind = clean_str(body.get("kind"), 20)
    if not title or not kind:
        return bad("title 与 kind 必填")
    template = clean_str(body.get("template"), 30) or ("hk_residency" if kind == "residency" else
                                                       "hk_bank" if kind == "bank" else "")
    if template and template not in TEMPLATES:
        return bad("未知模板: " + template)
    ts = now_iso()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO cb_case(kind,jurisdiction,path,title,template,status,target_date,risk_level,note,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (kind, clean_str(body.get("jurisdiction")) or "HK", clean_str(body.get("path")),
             title, template, "draft", clean_str(body.get("target_date")) or None,
             clean_str(body.get("risk_level")) or "normal", clean_str(body.get("note")), ts, ts))
        cid = cur.lastrowid
        for i, (key, name) in enumerate(TEMPLATES.get(template, [])):
            conn.execute(
                "INSERT INTO cb_stage(case_id,key,name,order_no,status) VALUES(?,?,?,?,?)",
                (cid, key, name, i, "doing" if i == 0 else "todo"))
    return 201, {"ok": True, "id": cid}


def case_patch(cid, body):
    allowed = ("title", "status", "target_date", "risk_level", "note", "path", "jurisdiction")
    fields, args = [], []
    for k in allowed:
        if k in body:
            if k == "status" and body[k] not in CASE_STATUS:
                return bad("非法状态: " + str(body[k]))
            fields.append(k + "=?")
            args.append(clean_str(body[k]) or None if k == "target_date" else clean_str(body[k]))
    if not fields:
        return bad("没有可更新字段")
    fields.append("updated_at=?")
    args.append(now_iso())
    args.append(cid)
    with connect() as conn:
        if not conn.execute("SELECT 1 FROM cb_case WHERE id=?", (cid,)).fetchone():
            return bad("案件不存在", 404)
        conn.execute("UPDATE cb_case SET " + ",".join(fields) + " WHERE id=?", args)
    return 200, {"ok": True}


def stage_advance(cid, key, body):
    actor = clean_str(body.get("actor"), 10) or "user"
    with connect() as conn:
        c = conn.execute("SELECT * FROM cb_case WHERE id=?", (cid,)).fetchone()
        if not c:
            return bad("案件不存在", 404)
        st = conn.execute("SELECT * FROM cb_stage WHERE case_id=? AND key=?", (cid, key)).fetchone()
        if not st:
            return bad("阶段不存在", 404)
        if actor == "agent" and key not in AGENT_ALLOWED.get(c["template"], set()):
            return bad("该阶段必须由用户本人操作，Agent 不能推进", 403)
        ts = now_iso()
        conn.execute("UPDATE cb_stage SET status='done', done_at=?, actor=? WHERE id=?",
                     (ts, actor, st["id"]))
        nxt = conn.execute(
            "SELECT id,key FROM cb_stage WHERE case_id=? AND order_no>? ORDER BY order_no LIMIT 1",
            (cid, st["order_no"])).fetchone()
        if nxt:
            conn.execute("UPDATE cb_stage SET status='doing' WHERE id=?", (nxt["id"],))
            upd = "UPDATE cb_case SET updated_at=?"
            args = [ts]
            if c["status"] == "draft":
                upd += ",status='researching'"
            conn.execute(upd + " WHERE id=?", args + [cid])
    return 200, {"ok": True}


# ---------------------------------------------------------------- 材料 / 预约 / 机构 / 费用
def _case_exists(conn, cid):
    return conn.execute("SELECT 1 FROM cb_case WHERE id=?", (cid,)).fetchone()


def documents_list(cid):
    with connect() as conn:
        return 200, {"ok": True, "items": rows(conn.execute(
            "SELECT * FROM cb_document WHERE case_id=? ORDER BY id", (cid,)))}


def document_upsert(body):
    cid = int(body.get("case_id") or 0)
    doc_type = clean_str(body.get("doc_type"), 80)
    status = clean_str(body.get("status")) or "missing"
    if not cid or not doc_type:
        return bad("case_id 与 doc_type 必填")
    if status not in DOC_STATUS:
        return bad("非法材料状态: " + status)
    with connect() as conn:
        if not _case_exists(conn, cid):
            return bad("案件不存在", 404)
        did = int(body.get("id") or 0)
        if did:
            conn.execute(
                "UPDATE cb_document SET doc_type=?,status=?,expires_on=?,vault_ref=?,updated_at=? WHERE id=? AND case_id=?",
                (doc_type, status, clean_str(body.get("expires_on")) or None,
                 clean_str(body.get("vault_ref"), 300), now_iso(), did, cid))
            return 200, {"ok": True, "id": did}
        cur = conn.execute(
            "INSERT INTO cb_document(case_id,stage_key,doc_type,status,expires_on,vault_ref,updated_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (cid, clean_str(body.get("stage_key")), doc_type, status,
             clean_str(body.get("expires_on")) or None, clean_str(body.get("vault_ref"), 300), now_iso()))
        return 201, {"ok": True, "id": cur.lastrowid}


def appointments_list(qs):
    with connect() as conn:
        sql = "SELECT * FROM cb_appointment"
        args = []
        if qs.get("case_id"):
            sql += " WHERE case_id=?"
            args.append(int(qs["case_id"]))
        sql += " ORDER BY scheduled_at"
        return 200, {"ok": True, "items": rows(conn.execute(sql, args))}


def appointment_create(body):
    cid = int(body.get("case_id") or 0)
    scheduled = clean_str(body.get("scheduled_at"), 40)
    if not cid or not scheduled:
        return bad("case_id 与 scheduled_at 必填")
    with connect() as conn:
        if not _case_exists(conn, cid):
            return bad("案件不存在", 404)
        cur = conn.execute(
            "INSERT INTO cb_appointment(case_id,provider_id,kind,scheduled_at,location,status,result,created_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (cid, body.get("provider_id") or None, clean_str(body.get("kind")) or "visit",
             scheduled, clean_str(body.get("location")), clean_str(body.get("status")) or "planned",
             clean_str(body.get("result")), now_iso()))
        return 201, {"ok": True, "id": cur.lastrowid}


def providers_list(qs):
    with connect() as conn:
        sql = "SELECT * FROM cb_provider"
        if qs.get("type"):
            sql += " WHERE type=?"
        sql += " ORDER BY id DESC"
        return 200, {"ok": True, "items": rows(conn.execute(sql, (qs.get("type"),) if qs.get("type") else ()))}


def provider_create(body):
    name = clean_str(body.get("name"), 120)
    ptype = clean_str(body.get("type"))
    if not name or ptype not in PROVIDER_TYPES:
        return bad("name 必填，type 必须是 " + "/".join(PROVIDER_TYPES))
    tier = clean_str(body.get("tier")) or "T2"
    if tier not in POLICY_TIERS:
        return bad("非法来源等级")
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO cb_provider(name,type,jurisdiction,license_no,license_source_url,verified_at,tier,risk_flags,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (name, ptype, clean_str(body.get("jurisdiction")), clean_str(body.get("license_no")),
             clean_str(body.get("license_source_url"), 300), clean_str(body.get("verified_at")) or None,
             tier, clean_str(body.get("risk_flags"), 300), now_iso()))
        return 201, {"ok": True, "id": cur.lastrowid}


def costs_list(qs):
    with connect() as conn:
        cid = qs.get("case_id")
        sql = "SELECT * FROM cb_cost"
        if cid:
            sql += " WHERE case_id=?"
        sql += " ORDER BY id DESC"
        items = rows(conn.execute(sql, (int(cid),) if cid else ()))
        summary = {}
        for r in items:
            key = r["currency"] + "|" + r["status"]
            summary[key] = summary.get(key, 0) + r["amount"]
    return 200, {"ok": True, "items": items, "summary": summary}


def cost_create(body):
    cid = int(body.get("case_id") or 0)
    item = clean_str(body.get("item"), 120)
    if not cid or not item:
        return bad("case_id 与 item 必填")
    try:
        amount = float(body.get("amount") or 0)
    except (TypeError, ValueError):
        return bad("amount 必须是数字")
    with connect() as conn:
        if not _case_exists(conn, cid):
            return bad("案件不存在", 404)
        cur = conn.execute(
            "INSERT INTO cb_cost(case_id,item,currency,amount,status,paid_at,receipt_ref,created_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (cid, item, clean_str(body.get("currency")) or "HKD", amount,
             clean_str(body.get("status")) or "planned", clean_str(body.get("paid_at")) or None,
             clean_str(body.get("receipt_ref"), 200), now_iso()))
        return 201, {"ok": True, "id": cur.lastrowid}


# ---------------------------------------------------------------- 政策情报
def policy_list(qs):
    where, args = [], []
    for key in ("jurisdiction", "topic", "source_tier", "status"):
        if qs.get(key):
            where.append(key + "=?")
            args.append(qs[key])
    sql = "SELECT * FROM cb_policy_event"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT " + str(min(int(qs.get("limit") or 100), 300))
    with connect() as conn:
        return 200, {"ok": True, "items": rows(conn.execute(sql, args))}


def policy_create(body):
    topic = clean_str(body.get("topic"), 80)
    url = clean_str(body.get("source_url"), 400)
    claim = clean_str(body.get("claim"), 1000)
    tier = clean_str(body.get("source_tier")) or "T4"
    if not topic or not claim:
        return bad("topic 与 claim 必填")
    if tier not in POLICY_TIERS:
        return bad("非法来源等级")
    if not url.startswith("http"):
        return bad("source_url 必须是 http(s) 链接")
    official = 1 if body.get("official") and tier in ("T0", "T1") else 0
    # 非官方来源一律只能停在 lead；官方来源可直接 verified。
    status = "verified" if official else "lead"
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO cb_policy_event(jurisdiction,topic,source_tier,source_url,official,published_at,"
            "fetched_at,claim,effective_at,expires_at,status,diff,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (clean_str(body.get("jurisdiction")) or "HK", topic, tier, url, official,
             clean_str(body.get("published_at")) or None, now_iso(), claim,
             clean_str(body.get("effective_at")) or None, clean_str(body.get("expires_at")) or None,
             status, clean_str(body.get("diff"), 500), clean_str(body.get("note"), 300)))
        return 201, {"ok": True, "id": cur.lastrowid, "status": status}


def policy_verify(pid, body):
    url = clean_str(body.get("source_url"), 400)
    tier = clean_str(body.get("source_tier")) or "T0"
    if tier not in ("T0", "T1"):
        return bad("只有 T0/T1 官方来源可以核实")
    if not url.startswith("http"):
        return bad("必须提供官方链接")
    with connect() as conn:
        p = conn.execute("SELECT * FROM cb_policy_event WHERE id=?", (pid,)).fetchone()
        if not p:
            return bad("条目不存在", 404)
        conn.execute(
            "UPDATE cb_policy_event SET status='verified',source_tier=?,source_url=?,official=1,"
            "note=CASE WHEN note='' THEN '已用官方来源核实' ELSE note END WHERE id=?",
            (tier, url, pid))
    return 200, {"ok": True}


def policy_refresh():
    return 200, {
        "ok": True, "added": 0,
        "msg": "抓取连接器属于 P1-7，本期只支持手工录入线索与官方核实。"
    }


# ---------------------------------------------------------------- 网络资产
def assets_list(qs):
    where, args = [], []
    for key in ("kind", "status", "jurisdiction"):
        if qs.get(key):
            where.append(key + "=?")
            args.append(qs[key])
    sql = "SELECT * FROM cb_network_asset"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY renewal_on IS NULL, renewal_on, id"
    with connect() as conn:
        items = rows(conn.execute(sql, args))
    for a in items:
        a["compliant_exit"] = bool(a["compliant_exit"])
    return 200, {"ok": True, "items": items}


def asset_create(body):
    kind = clean_str(body.get("kind"))
    if kind not in ASSET_KINDS:
        return bad("kind 必须是 " + "/".join(ASSET_KINDS))
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO cb_network_asset(kind,provider,jurisdiction,identifier_tail,plan,cost,currency,"
            "renewal_on,bound_services,compliant_exit,status,note,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (kind, clean_str(body.get("provider")), clean_str(body.get("jurisdiction")),
             clean_str(body.get("identifier_tail"), 8), clean_str(body.get("plan"), 120),
             float(body.get("cost") or 0), clean_str(body.get("currency")) or "CNY",
             clean_str(body.get("renewal_on")) or None, clean_str(body.get("bound_services"), 200),
             1 if body.get("compliant_exit") else 0, clean_str(body.get("status")) or "active",
             clean_str(body.get("note"), 300), now_iso()))
        return 201, {"ok": True, "id": cur.lastrowid}


def asset_patch(aid, body):
    fields, args = [], []
    for k in ("provider", "jurisdiction", "plan", "currency", "renewal_on", "bound_services", "status", "note"):
        if k in body:
            fields.append(k + "=?")
            args.append(clean_str(body[k]) or None if k == "renewal_on" else clean_str(body[k]))
    for k in ("cost",):
        if k in body:
            fields.append(k + "=?")
            args.append(float(body[k] or 0))
    if "compliant_exit" in body:
        fields.append("compliant_exit=?")
        args.append(1 if body["compliant_exit"] else 0)
    if "kind" in body:
        if body["kind"] not in ASSET_KINDS:
            return bad("非法资产类型")
        fields.append("kind=?")
        args.append(body["kind"])
    if not fields:
        return bad("没有可更新字段")
    fields.append("updated_at=?")
    args.append(now_iso())
    args.append(aid)
    with connect() as conn:
        if not conn.execute("SELECT 1 FROM cb_network_asset WHERE id=?", (aid,)).fetchone():
            return bad("资产不存在", 404)
        conn.execute("UPDATE cb_network_asset SET " + ",".join(fields) + " WHERE id=?", args)
    return 200, {"ok": True}


def _probe(url):
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "workbench-crossborder/1.0"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return True, int((time.time() - t0) * 1000), r.status, ""
    except urllib.error.HTTPError as e:
        # 405/403 也说明网络可达，只是方法被拒
        return e.code < 500, int((time.time() - t0) * 1000), e.code, ""
    except Exception as e:  # noqa: BLE001
        return False, int((time.time() - t0) * 1000), 0, str(e)[:200]


def network_check(body):
    group = clean_str(body.get("target_group")) or "hk_gov"
    if group not in TARGET_GROUPS:
        return bad("未知目标组: " + group)
    aid = body.get("asset_id") or None
    results = []
    with connect() as conn:
        for url in TARGET_GROUPS[group]:
            ok, ms, code, err = _probe(url)
            ts = now_iso()
            conn.execute(
                "INSERT INTO cb_network_check(asset_id,target_group,target_url,method,ok,latency_ms,status_code,dns_ok,checked_at,error)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (aid, group, url, "head", 1 if ok else 0, ms, code, 1, ts, err))
            results.append({"url": url, "ok": ok, "latency_ms": ms, "status_code": code, "error": err})
    return 200, {"ok": True, "target_group": group, "results": results}


def checks_list(qs):
    where, args = [], []
    if qs.get("asset_id"):
        where.append("asset_id=?")
        args.append(int(qs["asset_id"]))
    days = min(int(qs.get("days") or 7), 90)
    since = (datetime.now(TZ) - timedelta(days=days)).isoformat(timespec="seconds")
    where.append("checked_at>=?")
    args.append(since)
    with connect() as conn:
        return 200, {"ok": True, "items": rows(conn.execute(
            "SELECT * FROM cb_network_check WHERE " + " AND ".join(where) +
            " ORDER BY id DESC LIMIT 200", args))}


def renewals(qs):
    days = min(int(qs.get("days") or 30), 365)
    until = (datetime.now(TZ) + timedelta(days=days)).date().isoformat()
    with connect() as conn:
        return 200, {"ok": True, "items": rows(conn.execute(
            "SELECT * FROM cb_network_asset WHERE renewal_on IS NOT NULL AND renewal_on<=? AND status!='retired'"
            " ORDER BY renewal_on", (until,)))}


# ---------------------------------------------------------------- 总览
def overview():
    with connect() as conn:
        cases = rows(conn.execute(
            "SELECT id,kind,title,status,target_date,updated_at FROM cb_case ORDER BY id DESC"))
        for c in cases:
            c["current_stage"] = (conn.execute(
                "SELECT name FROM cb_stage WHERE case_id=? AND status='doing' LIMIT 1", (c["id"],)).fetchone()
                or {"name": ""})["name"]
        counts = {}
        for c in cases:
            counts[c["status"]] = counts.get(c["status"], 0) + 1
        until30 = (datetime.now(TZ) + timedelta(days=30)).date().isoformat()
        docs_missing = conn.execute(
            "SELECT COUNT(*) FROM cb_document WHERE status IN ('missing','expired')").fetchone()[0]
        appts = rows(conn.execute(
            "SELECT * FROM cb_appointment WHERE scheduled_at>=? AND status IN ('planned','confirmed')"
            " ORDER BY scheduled_at LIMIT 10", (today(),)))
        renew = rows(conn.execute(
            "SELECT * FROM cb_network_asset WHERE renewal_on IS NOT NULL AND renewal_on<=? AND status!='retired'"
            " ORDER BY renewal_on", (until30,)))
        policy = rows(conn.execute(
            "SELECT * FROM cb_policy_event WHERE status IN ('verified','disputed') ORDER BY id DESC LIMIT 6"))
        sums = rows(conn.execute(
            "SELECT currency,status,SUM(amount) AS amount FROM cb_cost GROUP BY currency,status"))
    return 200, {"ok": True, "cases": cases, "status_counts": counts, "docs_attention": docs_missing,
                 "appointments": appts, "renewals": renew, "policy": policy, "costs": sums}


# ---------------------------------------------------------------- 路由
ROUTES = []


def route(method, pattern, handler):
    ROUTES.append((method, re.compile("^" + pattern + "$"), handler))


route("GET", r"/api/cb/overview", lambda m, b, q: overview())
route("GET", r"/api/cb/cases", lambda m, b, q: case_list(q))
route("POST", r"/api/cb/cases", lambda m, b, q: case_create(b))
route("GET", r"/api/cb/cases/(\d+)", lambda m, b, q: case_detail(int(m.group(1))))
route("PATCH", r"/api/cb/cases/(\d+)", lambda m, b, q: case_patch(int(m.group(1)), b))
route("POST", r"/api/cb/cases/(\d+)/stages/([a-z_]+)/advance",
      lambda m, b, q: stage_advance(int(m.group(1)), m.group(2), b))
route("GET", r"/api/cb/cases/(\d+)/documents", lambda m, b, q: documents_list(int(m.group(1))))
route("POST", r"/api/cb/documents", lambda m, b, q: document_upsert(b))
route("GET", r"/api/cb/appointments", lambda m, b, q: appointments_list(q))
route("POST", r"/api/cb/appointments", lambda m, b, q: appointment_create(b))
route("GET", r"/api/cb/providers", lambda m, b, q: providers_list(q))
route("POST", r"/api/cb/providers", lambda m, b, q: provider_create(b))
route("GET", r"/api/cb/costs", lambda m, b, q: costs_list(q))
route("POST", r"/api/cb/costs", lambda m, b, q: cost_create(b))
route("GET", r"/api/cb/policy/feed", lambda m, b, q: policy_list(q))
route("POST", r"/api/cb/policy", lambda m, b, q: policy_create(b))
route("POST", r"/api/cb/policy/refresh", lambda m, b, q: policy_refresh())
route("POST", r"/api/cb/policy/(\d+)/verify", lambda m, b, q: policy_verify(int(m.group(1)), b))
route("GET", r"/api/cb/network/assets", lambda m, b, q: assets_list(q))
route("POST", r"/api/cb/network/assets", lambda m, b, q: asset_create(b))
route("PATCH", r"/api/cb/network/assets/(\d+)", lambda m, b, q: asset_patch(int(m.group(1)), b))
route("POST", r"/api/cb/network/check", lambda m, b, q: network_check(b))
route("GET", r"/api/cb/network/checks", lambda m, b, q: checks_list(q))
route("GET", r"/api/cb/network/renewals", lambda m, b, q: renewals(q))
route("GET", r"/api/health", lambda m, b, q: (200, {"ok": True, "service": "crossborder", "time": now_iso()}))


class Handler(BaseHTTPRequestHandler):
    server_version = "crossborder/0.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        print("[crossborder] " + (fmt % args))

    def _send(self, code, payload, ctype="application/json; charset=utf-8"):
        data = payload if isinstance(payload, bytes) else json.dumps(
            payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        raw = self.rfile.read(min(n, 2 * 1024 * 1024))
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            return None

    def _dispatch(self, method):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path.startswith("/static/"):
            return self._static(path[len("/static/"):])
        body = self._body() if method in ("POST", "PATCH", "PUT") else {}
        if body is None:
            return self._send(400, {"ok": False, "msg": "JSON 解析失败"})
        for m, rx, fn in ROUTES:
            if m == method and rx.match(path):
                try:
                    code, payload = fn(rx.match(path), body, qs)
                except Exception as e:  # noqa: BLE001
                    code, payload = 500, {"ok": False, "msg": "内部错误: " + str(e)[:300]}
                return self._send(code, payload)
        if method == "OPTIONS":
            self.send_response(204)
            self.send_header("Allow", "GET,POST,PATCH,OPTIONS")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        return self._send(404, {"ok": False, "msg": "not found"})

    def _static(self, name):
        safe = os.path.normpath(name).lstrip("\\/")
        full = os.path.join(STATIC_DIR, safe)
        if not os.path.abspath(full).startswith(os.path.abspath(STATIC_DIR)) or not os.path.isfile(full):
            return self._send(404, {"ok": False, "msg": "not found"})
        ctype = {"html": "text/html; charset=utf-8", "css": "text/css; charset=utf-8",
                 "js": "application/javascript; charset=utf-8", "svg": "image/svg+xml",
                 "png": "image/png"}.get(full.rsplit(".", 1)[-1], "application/octet-stream")
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype)

    def do_GET(self):  # noqa: N802
        self._dispatch("GET")

    def do_HEAD(self):  # noqa: N802
        self._dispatch("GET")

    def do_POST(self):  # noqa: N802
        self._dispatch("POST")

    def do_PATCH(self):  # noqa: N802
        self._dispatch("PATCH")

    def do_OPTIONS(self):  # noqa: N802
        self._dispatch("OPTIONS")


def main():
    init_db()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    srv.daemon_threads = True
    print("[crossborder] listening http://%s:%d" % (HOST, PORT))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
