# -*- coding: utf-8 -*-
"""Ingest 归一化层：把各来源的原始条目统一成 RawItem。

约束：
- 只做文本清洗与字段补齐，不猜业务含义（分类在 classify.py）。
- 时间统一转成 +08:00 的 ISO8601；解析失败保留原值并标 published_ok=False。
- URL 只做「规范化」不做「跟随」：不请求原文，避免采集阶段被反爬拦截。
"""
import hashlib
import html
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

TZ = timezone(timedelta(hours=8))

_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"[\s\u3000]+")
_PUNCT_RE = re.compile(r"[^\w\u4e00-\u9fa5]+")
_CN_RE = re.compile(r"[\u4e00-\u9fa5]")

TRACKING_PREFIXES = ("utm_", "spm", "from", "source", "ref", "share", "fbclid",
                     "gclid", "yclid", "scene", "clicktime")


def now_iso():
    return datetime.now(TZ).isoformat(timespec="seconds")


def clean_text(value, limit=None):
    """去 HTML 标签、压缩空白；limit 按字符截断（用于正文摘要）。"""
    if value is None:
        return ""
    text = html.unescape(str(value))
    text = _TAG_RE.sub(" ", text)
    text = _SPACE_RE.sub(" ", text).strip()
    if limit and len(text) > limit:
        return text[:limit].rstrip() + "…"
    return text


def strip_html(value):
    return clean_text(value)


def canonical_url(url):
    """URL 规范化：去掉 fragment、跟踪参数、末尾斜杠，host 小写。

    规范化只用于去重键，展示仍用原始 URL。
    """
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        p = urlparse(raw)
    except Exception:                                          # noqa: BLE001
        return raw
    if not p.scheme:
        return raw
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if not k.lower().startswith(TRACKING_PREFIXES)]
    path = p.path.rstrip("/") or "/"
    return urlunparse((p.scheme.lower(), p.netloc.lower(), path,
                       "", urlencode(query), ""))


def raw_id(source, url_key, title, published_at=""):
    """条目唯一键：来源 + 规范化 URL + 标题（发布时间只作弱因子）。

    同一条内容被不同来源转载时 raw_id 不同，靠 simhash 聚类合并；
    同一来源重复抓取则命中同一个 raw_id。
    """
    base = "|".join([(source or "").strip(), url_key or "",
                     title_norm(title), (published_at or "")[:10]])
    return hashlib.sha1(base.encode("utf-8")).hexdigest()


def title_norm(title):
    """标题归一化：只留中英文数字，用于「完全同题」判定。"""
    return _PUNCT_RE.sub("", (title or "").lower())[:120]


def parse_time(value):
    """把常见时间格式转成 +08:00 ISO8601。解析不了返回 (原值, False)。"""
    if not value:
        return "", False
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return dt.astimezone(TZ).isoformat(timespec="seconds"), True
    raw = str(value).strip()
    if not raw:
        return "", False

    # RFC822（RSS 常见）：Wed, 05 Nov 2026 07:20:00 GMT
    if "," in raw or raw.endswith("GMT") or raw.endswith("UTC"):
        try:
            from email.utils import parsedate_to_datetime
            dt = parsedate_to_datetime(raw)
            if dt is not None:
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=TZ)
                return dt.astimezone(TZ).isoformat(timespec="seconds"), True
        except Exception:                                     # noqa: BLE001
            pass

    txt = raw.replace("Z", "+00:00").replace("/", "-")
    # 「2026年11月05日 07:20」→「2026-11-05 07:20」
    txt = re.sub(r"年|月", "-", txt).replace("日", " ")
    txt = _SPACE_RE.sub(" ", txt).strip().replace(" ", "T", 1)
    # 纯日期补 12:00，避免 00:00 被误判成「昨天更早」
    if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", txt):
        txt += "T12:00:00"
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S.%f"):
        try:
            dt = datetime.strptime(txt[:len(datetime.now().strftime(fmt))], fmt)
            return dt.replace(tzinfo=TZ).isoformat(timespec="seconds"), True
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(txt)
    except ValueError:
        return raw, False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ).isoformat(timespec="seconds"), True


def guess_lang(text):
    return "zh" if len(_CN_RE.findall(text or "")) >= 3 else "en"


def make_item(*, source, source_type, url="", title="", summary="",
              content="", author="", published_at="", region="",
              credibility=0.7, license_note="rss-summary", extra=None):
    """构造统一 RawItem（未去重、未分类、未打分）。"""
    title_c = clean_text(title, 300)
    summary_c = clean_text(summary, 600)
    content_c = clean_text(content, 1200)
    url_key = canonical_url(url)
    pub, pub_ok = parse_time(published_at)
    text_for_lang = title_c or summary_c or content_c
    item = {
        "raw_id": raw_id(source, url_key, title_c, pub),
        "source": source,
        "source_type": source_type,
        "url": (url or "").strip(),
        "url_key": url_key,
        "title": title_c,
        "summary": summary_c,
        "content": content_c,
        "author": clean_text(author, 80),
        "published_at": pub,
        "published_ok": pub_ok,
        "fetched_at": now_iso(),
        "lang": guess_lang(text_for_lang),
        "region": region or ("cn" if guess_lang(text_for_lang) == "zh" else "global"),
        "credibility": round(float(credibility), 3),
        "license": license_note,
        "title_norm": title_norm(title_c),
        "extra": extra or {},
    }
    return item
