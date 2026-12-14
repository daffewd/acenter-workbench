# -*- coding: utf-8 -*-
"""采集编排：拉邮件 → 抽取 → 落草稿。

链路（docs/wool_羊毛看板设计开发文档.md §4 FR-08）：
    邮件源（IMAP / Gmail API）→ 正文清洗 → 规则解析（优先）或 LLM 抽取
    → mail_hit（留证据）+ draft（草稿）→ 人工确认 → deal 表

配置在 data/wool/config.json：
    {
      "source": "imap",                 # imap | gmail_api
      "days": 30,                       # 回看天数
      "limit": 30,                      # 单次最多取几封
      "senders": ["<EMAIL>", "topcashback.com"],
      "keywords": ["羊毛汇总", "Cash Back", "off"],
      "prefer_llm": false
    }
"""
import json
import os

import db
import deals
import extractor
import mailer

CONFIG_PATH = os.path.join(db.DATA_DIR, "config.json")

DEFAULT_CONFIG = {
    "source": "imap",
    "days": 30,
    "limit": 30,
    "senders": ["<EMAIL>", "topcashback.com", "selfridges.com"],
    "keywords": ["羊毛汇总", "Cash Back", "cashback", "% off", "off ",
                 "优惠", "返现", "礼遇", "福利", "立减", "红包", "免费额度", "折扣"],
    "prefer_llm": False,
    "backfill_first_run": True,
    # 只有这些发件人的邮件才允许走 LLM 抽取（营销邮件抽起来慢、价值低）
    "llm_sources": ["<EMAIL>"],
    # 单轮最多用 LLM 抽几封（每次调用几十秒，必须有上限）
    "llm_max_per_run": 3,
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            user = json.load(fh)
        if isinstance(user, dict):
            cfg.update(user)
    except Exception:
        pass
    return cfg


def save_config(patch):
    cfg = load_config()
    cfg.update(patch or {})
    db.ensure_dirs()
    with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
    return cfg


def collect(conn, source=None, days=None, limit=None, prefer_llm=None, progress=None):
    """跑一轮采集。返回统计 dict。"""
    cfg = load_config()
    source_name = source or cfg.get("source") or "imap"
    days = int(days if days is not None else cfg.get("days", 30))
    limit = int(limit if limit is not None else cfg.get("limit", 30))
    prefer_llm = bool(prefer_llm if prefer_llm is not None else cfg.get("prefer_llm"))

    src = mailer.build_source(source_name)
    ok, why = src.available()
    if not ok:
        return {"ok": False, "error": why, "source": source_name}

    # 首次运行做一次回补（把游标之前的存量邮件也收进来），之后只取新的
    first_run = conn.execute("SELECT COUNT(*) FROM mail_hit").fetchone()[0] == 0
    since_uid = 0 if (first_run and cfg.get("backfill_first_run", True)) else None

    mails = src.fetch(since_days=days, limit=limit,
                      keywords=cfg.get("keywords"), senders=cfg.get("senders"),
                      since_uid=since_uid)
    stats = {"ok": True, "source": source_name, "mails": len(mails), "hits": 0,
             "drafts": 0, "modes": {}, "errors": [], "backfill": bool(first_run)}

    for mail in mails:
        try:
            hit_id = deals.save_mail_hit(conn, source_name, mail)
            stats["hits"] += 1
            # 已经抽过的邮件不再重复抽
            already = conn.execute("SELECT COUNT(*) FROM draft WHERE mail_hit_id=?",
                                    (hit_id,)).fetchone()[0]
            if already:
                continue
            # LLM 抽取的闸门：只在白名单发件人 + 单轮配额内才走模型
            allow_llm = prefer_llm
            if not allow_llm:
                llm_sources = [s.lower() for s in (cfg.get("llm_sources") or []) if s]
                addr = (mail.get("from_addr") or "").lower()
                allow_llm = (not llm_sources) or any(s in addr for s in llm_sources)
                allow_llm = allow_llm and stats.get("llm_used", 0) < int(
                    cfg.get("llm_max_per_run", 3))
            items, mode, err = extractor.extract(mail, prefer_llm=prefer_llm,
                                                 allow_llm=allow_llm)
            if mode == "llm":
                stats["llm_used"] = stats.get("llm_used", 0) + 1
            stats["modes"][mode] = stats["modes"].get(mode, 0) + 1
            if err:
                stats["errors"].append("%s: %s" % (mail.get("subject", "")[:40], err))
            for item in items:
                deals.save_draft(conn, item, origin="mail", mail_hit_id=hit_id,
                                 raw=mail.get("body", "")[:4000])
                stats["drafts"] += 1
        except Exception as exc:
            stats["errors"].append("%s: %s" % (mail.get("subject", "")[:40], exc))
        if progress:
            progress(mail, stats)
    return stats


def scan_now(conn, notify=True):
    """到期扫描（薄封装，避免 server 直接 import reminders 的细节）。"""
    import reminders
    return reminders.scan(conn, notify=notify)
