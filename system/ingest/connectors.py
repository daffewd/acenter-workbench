# -*- coding: utf-8 -*-
"""Ingest 连接器：把本机已有来源接到统一管线。

原则：
- 连接器只「拉取 + 归一化」，不做打分、不写库。
- 单个连接器失败只影响自己，不阻塞其他源（由 server.py 捕获记录）。
- 默认只接本机应用（热榜/新闻联播/媒体/职业/跨境政策），RSS 作为可选外部源，
  外网不可用时失败会进入 connector_state，不影响本机数据。
"""
import json
import os
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

import normalize

TZ = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "sources.json")
TIMEOUT = 6.0

with open(CONFIG_PATH, "r", encoding="utf-8") as f:
    CONFIG = json.load(f)


def _get(url, timeout=TIMEOUT):
    req = urllib.request.Request(url, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _get_text(url, timeout=TIMEOUT):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Workbench-Ingest/1.0 (+personal use)"}, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


# ---------------------------------------------------------------- 热榜
def fetch_hotlist():
    sources = CONFIG.get("hotlist_sources") or ["weibo", "zhihu", "baidu"]
    limit = int(CONFIG.get("hotlist_limit") or 15)
    url = ("http://127.0.0.1:58011/api/newsnow/hot/batch?sources=%s&limit=%d"
           % (",".join(sources), limit))
    data = _get(url)
    items = data.get("items") or []
    if not items and data.get("errors"):
        raise RuntimeError("热榜全部来源失败：%s" % str(data.get("errors"))[:120])
    out = []
    for x in items:
        sid = x.get("source_id") or "hotlist"
        out.append(normalize.make_item(
            source="hotlist/%s" % sid, source_type="social",
            url=x.get("url") or "", title=x.get("title") or "",
            summary=x.get("desc") or "", published_at=x.get("pub_date") or "",
            region="cn", credibility=0.6, license_note="public-rank",
            extra={"rank": x.get("rank"), "heat": x.get("heat_text"),
                   "platform": x.get("platform")}))
    return out


# ---------------------------------------------------------------- 新闻联播
def fetch_xwlb():
    data = _get("http://127.0.0.1:58019/api/dashboard")
    body = data.get("data") or {}
    ep = body.get("latest_episode") or {}
    items = body.get("latest_items") or []
    day = ep.get("d") or ""
    out = []
    for x in items:
        out.append(normalize.make_item(
            source="xwlb", source_type="news",
            url=x.get("url") or "", title=x.get("title") or "",
            summary="", published_at=(day + " 19:00:00") if day else "",
            region="cn", credibility=0.9, license_note="public-broadcast",
            extra={"duration": x.get("duration"), "episode": day,
                   "episode_title": ep.get("title")}))
    return out


# ---------------------------------------------------------------- 媒体成稿
def fetch_media():
    data = _get("http://127.0.0.1:58005/api/articles?limit=%d"
                % int(CONFIG.get("media_limit") or 20))
    items = data.get("items") or []
    out = []
    for x in items:
        platform = x.get("analytics_platform") or "media"
        hot = x.get("hotspot_source") or {}
        title = x.get("title") or hot.get("hotspot_title") or ""
        out.append(normalize.make_item(
            source="media/%s" % platform, source_type="media-analysis",
            url="", title=title, summary=x.get("summary") or "",
            content=x.get("content") or "",
            published_at=x.get("created_at") or "",
            region="cn", credibility=0.55, license_note="internal-draft",
            extra={"article_id": x.get("id"), "hotspot": hot.get("hotspot_title"),
                   "platforms": x.get("platforms")}))
    return out


# ---------------------------------------------------------------- 职业
def fetch_career():
    data = _get("http://127.0.0.1:58017/api/items?limit=%d"
                % int(CONFIG.get("career_limit") or 30))
    items = data.get("items") or []
    out = []
    for x in items:
        src = x.get("source") or "career"
        title = x.get("title") or ""
        parts = [p for p in [x.get("company"), x.get("city"), x.get("salary")] if p]
        out.append(normalize.make_item(
            source="career/%s" % src, source_type="job",
            url=x.get("url") or "", title=title,
            summary=" · ".join(str(p) for p in parts),
            published_at=x.get("created_at") or "",
            region="cn", credibility=0.75, license_note="public-listing",
            extra={"job_id": x.get("id"), "company": x.get("company"),
                   "city": x.get("city"), "salary": x.get("salary")}))
    return out


# ---------------------------------------------------------------- 跨境政策
def fetch_policy():
    data = _get("http://127.0.0.1:58026/api/cb/policy/feed?limit=%d"
                % int(CONFIG.get("policy_limit") or 30))
    items = data.get("items") if isinstance(data, dict) else data
    out = []
    for x in items or []:
        out.append(normalize.make_item(
            source="policy/%s" % (x.get("jurisdiction") or "cb"),
            source_type="policy",
            url=x.get("url") or x.get("link") or "",
            title=x.get("title") or "",
            summary=x.get("summary") or x.get("content") or "",
            published_at=x.get("published_at") or x.get("published") or "",
            region=x.get("jurisdiction") or "global",
            credibility=0.85, license_note="official-link",
            extra={"level": x.get("level"), "status": x.get("status"),
                   "jurisdiction": x.get("jurisdiction")}))
    return out


# ---------------------------------------------------------------- RSS（可选）
def _parse_feed(xml_text, feed):
    """解析 RSS 2.0 / Atom，返回条目列表。不依赖 feedparser。"""
    root = ET.fromstring(xml_text)
    out = []
    ns = {"atom": "http://www.w3.org/2005/Atom"}

    def text(node, *names):
        for name in names:
            child = node.find(name)
            if child is not None and (child.text or "").strip():
                return child.text.strip()
        return ""

    entries = root.findall(".//item") or root.findall(".//atom:entry", ns)
    for e in entries[:25]:
        if e.tag.endswith("item"):
            title = text(e, "title")
            link = text(e, "link")
            desc = text(e, "description")
            pub = text(e, "pubDate")
        else:
            title = text(e, "atom:title", ns)
            link_node = e.find("atom:link", ns)
            link = (link_node.get("href") if link_node is not None else "") or ""
            desc = text(e, "atom:summary", ns) or text(e, "atom:content", ns)
            pub = text(e, "atom:published", ns) or text(e, "atom:updated", ns)
        if not title:
            continue
        out.append(normalize.make_item(
            source="rss/%s" % (feed.get("name") or "feed"),
            source_type="news",
            url=urljoin(feed.get("url") or "", link),
            title=title, summary=desc, published_at=pub,
            region=feed.get("region") or "global",
            credibility=float(feed.get("trust") or 0.8),
            license_note="rss-summary"))
    return out


def fetch_rss():
    feeds = CONFIG.get("rss_feeds") or []
    if not feeds:
        return []
    out = []
    errors = []
    for feed in feeds:
        if not feed.get("enabled", True) or not feed.get("url"):
            continue
        try:
            out.extend(_parse_feed(_get_text(feed["url"]), feed))
        except Exception as exc:                               # noqa: BLE001
            errors.append("%s: %s" % (feed.get("name") or feed.get("url"), exc))
    if errors and not out:
        raise RuntimeError("；".join(errors)[:300])
    return out


CONNECTORS = {
    "hotlist": {"label": "热榜聚合", "type": "social", "trust": 0.6,
                "fetch": fetch_hotlist,
                "note": "本机 :58011，多平台热榜（只存标题/链接/摘要）"},
    "xwlb": {"label": "新闻联播", "type": "news", "trust": 0.9,
             "fetch": fetch_xwlb,
             "note": "本机 :58019，央视网原链 + 日期"},
    "media": {"label": "媒体成稿", "type": "media", "trust": 0.55,
              "fetch": fetch_media,
              "note": "本机 :58005，自有成稿与选题，非一手新闻"},
    "career": {"label": "职业岗位", "type": "job", "trust": 0.75,
               "fetch": fetch_career,
               "note": "本机 :58017，招聘岗位（只读列表）"},
    "policy": {"label": "跨境政策", "type": "policy", "trust": 0.85,
               "fetch": fetch_policy,
               "note": "本机 :58026，政策条目与官方链接"},
    "rss": {"label": "RSS 订阅", "type": "news", "trust": 0.8,
            "fetch": fetch_rss,
            "note": "可选外部源，在 sources.json 配置；外网不可用时失败隔离"},
}
