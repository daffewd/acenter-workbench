# -*- coding: utf-8 -*-
"""食品安全新闻聚合。

源分两类：
- 行业垂直源（食品伙伴网）：本身就在食品圈，抓回来的多为行业/监管内容
- 综合门户 RSS（中新网、新浪）：噪声大，靠关键词打分过滤出与食品安全相关的条目

相关性打分 = 核心关键词命中权重 + 弱相关关键词命中 + 源权重 + 时效性。
低于阈值的一律丢掉 —— 「食品安全新闻」里塞满小麦出口预测是这类应用的典型失败。
"""
import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

CACHE_TTL = 600          # 10 分钟内复用缓存
FETCH_TIMEOUT = 12

# ── 源定义 ────────────────────────────────────────────────────────────────
SOURCES = [
    {"id": "foodmate_news", "name": "食品伙伴网·食品资讯", "weight": 1.0, "kind": "food",
     "url": "https://news.foodmate.net/feed/rss.php?mid=21"},
    {"id": "foodmate_journal", "name": "食品伙伴网·食品网刊", "weight": 0.8, "kind": "food",
     "url": "https://news.foodmate.net/feed/rss.php?mid=107"},
    {"id": "chinanews_health", "name": "中新网·健康", "weight": 0.6, "kind": "general",
     "url": "https://www.chinanews.com.cn/rss/health.xml"},
    {"id": "chinanews_society", "name": "中新网·社会", "weight": 0.5, "kind": "general",
     "url": "https://www.chinanews.com.cn/rss/society.xml"},
    {"id": "sina_focus", "name": "新浪·国内焦点", "weight": 0.45, "kind": "general",
     "url": "https://rss.sina.com.cn/news/china/focus15.xml"},
]

# ── 关键词词典（核心命中权重高，弱相关只作辅助） ──────────────────────────
CORE_KEYWORDS = {
    "食品安全": 3.0, "食安": 3.0, "食物中毒": 3.5, "食源性疾病": 3.5, "食源性": 3.0,
    "抽检": 2.6, "不合格": 2.4, "召回": 2.6, "通报": 1.8, "警示": 1.6,
    "添加剂": 2.2, "防腐剂": 2.2, "苏丹红": 3.0, "添加剂超范围": 2.8,
    "过期": 2.2, "变质": 2.2, "霉变": 2.6, "腐败": 1.8, "变质肉": 3.0,
    "污染": 2.0, "重金属": 2.4, "农药残留": 2.8, "兽药残留": 2.6,
    "黄曲霉毒素": 2.6, "真菌毒素": 2.4, "微生物": 2.2, "沙门氏菌": 2.8,
    "李斯特菌": 2.6, "诺如": 2.4, "蜡样芽孢杆菌": 2.2, "致病菌": 2.4,
    "禁用物质": 2.8, "禁用": 1.8, "违规添加": 2.8, "掺假": 2.6, "以次充好": 2.4,
    "黑心": 2.6, "毒": 1.2, "非法添加": 2.8, "地沟油": 3.0, "瘦肉精": 3.0,
    "过敏": 1.4, "标签标识": 2.0, "标签": 1.2, "保质期": 2.0, "生产日期": 1.4,
    "许可证": 1.8, "处罚": 1.8, "罚款": 1.8, "查处": 2.0, "立案": 2.0,
    "曝光": 1.8, "监管": 1.2, "抽检结果": 2.4, "监督抽检": 2.6,
    "限量": 1.6, "国家标准": 1.6, "食品安全标准": 2.6, "GB 2762": 2.4,
    "GB 2761": 2.4, "GB 7718": 2.2, "新国标": 2.0, "食品安全法": 2.6,
    "餐饮": 1.4, "食堂": 1.4, "外卖": 1.2, "寄生虫": 2.0, "生食": 1.4,
    "猪肉": 1.2, "病死猪": 3.0, "牛羊": 1.0, "活猪": 1.0,
    "RASFF": 2.4, "预警": 1.6, "不合格产品": 2.6, "产品不合格": 2.4,
    "进口": 0.8, "出口": 0.7, "检疫": 1.6, "市场监督管理": 1.2,
}

WEAK_KEYWORDS = {
    "食品": 0.5, "食材": 0.8, "餐饮": 0.6, "农产品": 0.8, "生鲜": 0.8,
    "蔬菜": 0.6, "水果": 0.6, "乳制品": 0.8, "乳业": 0.8, "肉制品": 1.0,
    "饮料": 0.6, "酒": 0.4, "粮食": 0.6, "粮油": 0.6, "农产品": 0.8,
    "检测": 0.6, "监管": 0.6, "标准": 0.6, "抽检": 0.8, "消费者": 0.4,
    "餐厅": 0.6, "小吃": 0.8, "超市": 0.6, "菜市场": 0.9, "食品厂": 1.0,
    "饭店": 0.8, "食品行业": 0.8, "食品安全法": 1.0,
}

# 明显与食品安全无关的行情/外贸噪音，降权
NEGATIVE_KEYWORDS = {
    "出口预测", "价格预测", "期货", "合约", "行情", "市场行情", "谷物出口量",
    "关税", "海运费", "库存预估", "USDA", "供需报告",
}

CATEGORY_RULES = [
    ("抽检通报", ["抽检", "不合格", "监督抽检", "抽检结果", "合格产品"]),
    ("召回预警", ["召回", "预警", "风险警示", "紧急", "下架", "停止销售"]),
    ("标准法规", ["国家标准", "食品安全标准", "GB ", "新规", "法规", "条例", "办法", "公告", "限量"]),
    ("食源性疾病", ["食物中毒", "食源性疾病", "诺如", "沙门氏菌", "李斯特菌", "感染", "腹泻"]),
    ("监管执法", ["处罚", "查处", "立案", "罚款", "曝光", "监管部门", "整治"]),
    ("消费提示", ["提醒", "消费提示", "怎么吃", "如何", "注意", "食谱", "营养"]),
    ("行业动态", ["产业", "企业", "产能", "价格", "市场", "贸易", "养殖"]),
]

# 标题去重用的归一化
_PUNCT = re.compile(r"[\s　,，。.!！?？:：;；、\"'“”‘’()（）\[\]【】\-—_~·|]+")


class NewsError(RuntimeError):
    pass


# ══════════════════════════════════════════════════════════════════════════════
# 抓取
# ══════════════════════════════════════════════════════════════════════════════
def _http_get(url, timeout=FETCH_TIMEOUT):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with _OPENER.open(req, timeout=timeout) as resp:
        raw = resp.read()
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _parse_pub(text):
    """RSS 里的日期格式不统一，尽量解析成 'YYYY-MM-DD HH:MM'。"""
    if not text:
        return ""
    text = text.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
                "%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z",
                "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            dt = datetime.strptime(text, fmt)
            if dt.tzinfo:
                dt = dt.astimezone(TZ)
            return dt.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            continue
    try:
        dt = datetime.fromtimestamp(float(text), TZ)
        return dt.strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return text[:19]


def _strip_html(text):
    if not text:
        return ""
    text = re.sub(r"<script.*?</script>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<style.*?</style>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&")
    text = text.replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">")
    return re.sub(r"\s+", " ", text).strip()


def _parse_feed(xml_text, source):
    """解析 RSS 2.0 / Atom，不依赖 feedparser。"""
    root = ET.fromstring(xml_text)
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    out = []

    def text_of(node, *names):
        for name in names:
            child = node.find(name)
            if child is not None:
                body = "".join(child.itertext()) if list(child) else (child.text or "")
                if body.strip():
                    return body.strip()
        return ""

    entries = root.findall(".//item") or root.findall(".//atom:entry", ns)
    for entry in entries[:60]:
        if entry.tag.endswith("item"):
            title = text_of(entry, "title")
            link = text_of(entry, "link")
            desc = text_of(entry, "description")
            pub = text_of(entry, "pubDate")
        else:
            title = text_of(entry, "atom:title", ns)
            link_node = entry.find("atom:link", ns)
            link = (link_node.get("href") if link_node is not None else "") or ""
            desc = text_of(entry, "atom:summary", ns) or text_of(entry, "atom:content", ns)
            pub = text_of(entry, "atom:published", ns) or text_of(entry, "atom:updated", ns)
        if not title:
            continue
        out.append({
            "title": _strip_html(title)[:200],
            "summary": _strip_html(desc)[:500],
            "url": (link or "").strip(),
            "published_at": _parse_pub(pub),
            "source": source["id"],
            "source_name": source["name"],
            "source_kind": source["kind"],
            "weight": source["weight"],
        })
    return out


def fetch_source(source):
    """抓一个源，返回 (条目列表, 错误信息)。单个源失败不影响其它源。"""
    try:
        text = _http_get(source["url"])
        return _parse_feed(text, source), ""
    except urllib.error.HTTPError as exc:
        return [], "HTTP %s" % exc.code
    except Exception as exc:
        return [], "%s: %s" % (type(exc).__name__, exc)


# ══════════════════════════════════════════════════════════════════════════════
# 相关性打分
# ══════════════════════════════════════════════════════════════════════════════
def relevance(item, watch=None):
    """给一条新闻打相关性分，返回 (score, hits, category)。"""
    title = item.get("title") or ""
    summary = item.get("summary") or ""
    text = title + " " + summary
    score = 0.0
    hits = []
    for word, weight in CORE_KEYWORDS.items():
        if word in text:
            score += weight
            hits.append(word)
    weak = 0
    for word, weight in WEAK_KEYWORDS.items():
        if word in text:
            score += weight
            weak += 1
    for word in NEGATIVE_KEYWORDS:
        if word in text:
            score -= 1.2
    if watch:
        for kw in watch:
            if kw and kw in text:
                score += 2.5
                hits.append(kw)
    score += float(item.get("weight") or 0)

    category = "行业动态"
    for name, words in CATEGORY_RULES:
        if any(w in text for w in words):
            category = name
            break
    return round(score, 2), hits[:8], category


def _norm_title(title):
    return _PUNCT.sub("", title or "").lower()


def _is_duplicate(item, seen):
    """标题归一化后完全相同、或前 18 个字相同，视为重复。"""
    key = _norm_title(item.get("title"))
    if not key:
        return True
    if key in seen:
        return True
    prefix = key[:18]
    if prefix and prefix in seen:
        return True
    seen.add(key)
    seen.add(prefix)
    return False


def _recency_bonus(published_at):
    """越新分越高，最多 +0.8。"""
    try:
        dt = datetime.strptime(published_at, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
    except (TypeError, ValueError):
        return 0.0
    age_h = (datetime.now(TZ) - dt).total_seconds() / 3600.0
    if age_h < 0:
        return 0.0
    if age_h <= 12:
        return 0.8
    if age_h <= 48:
        return 0.5
    if age_h <= 24 * 7:
        return 0.2
    return 0.0


# ══════════════════════════════════════════════════════════════════════════════
# 聚合主入口
# ══════════════════════════════════════════════════════════════════════════════
_lock = threading.Lock()
_cache = {"items": [], "fetched_at": 0, "sources": []}


def _item_id(item):
    raw = (item.get("url") or "") + "|" + (item.get("title") or "")
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def collect(watch=None, force=False):
    """抓取全部源 → 打分过滤 → 去重排序。返回 (items, source_status, fetched_at)。"""
    now = time.time()
    with _lock:
        cached = _cache["items"]
        fetched_at = _cache["fetched_at"]
        if not force and cached and (now - fetched_at) < CACHE_TTL:
            return _apply_filter(cached, watch), _cache["sources"], fetched_at

    items = []
    status = []
    for source in SOURCES:
        rows, err = fetch_source(source)
        status.append({"id": source["id"], "name": source["name"],
                       "ok": bool(rows), "count": len(rows), "error": err})
        items.extend(rows)

    scored = []
    seen = set()
    for item in items:
        score, hits, category = relevance(item, watch)
        score += _recency_bonus(item.get("published_at"))
        if score < 1.6:
            continue
        if _is_duplicate(item, seen):
            continue
        item = dict(item)
        item["score"] = round(score, 2)
        item["hits"] = hits
        item["category"] = category
        item["id"] = _item_id(item)
        scored.append(item)

    # 分数高的在前；同分时新的在前
    scored.sort(key=lambda x: (x["score"], _ts_key(x.get("published_at"))), reverse=True)

    with _lock:
        _cache["items"] = scored
        _cache["fetched_at"] = now
        _cache["sources"] = status
    return _apply_filter(scored, watch), status, now


def _ts_key(published_at):
    try:
        return datetime.strptime(published_at, "%Y-%m-%d %H:%M").timestamp()
    except (TypeError, ValueError):
        return 0.0


def _apply_filter(items, watch):
    if not watch:
        return items
    keys = [k for k in watch if k]
    if not keys:
        return items
    out = []
    for item in items:
        text = (item.get("title") or "") + " " + (item.get("summary") or "")
        if any(k in text for k in keys):
            out.append(item)
    return out


def search(query, limit=40, force=False):
    """按关键词拉取并过滤。query 为空时返回全部已过滤条目。"""
    items, status, fetched_at = collect(watch=None, force=force)
    query = (query or "").strip()
    if query:
        terms = [t for t in re.split(r"[\s,，、]+", query) if t]
        picked = []
        for item in items:
            text = (item.get("title") or "") + " " + (item.get("summary") or "")
            if all(t in text for t in terms):
                picked.append(item)
        items = picked
    return items[:limit], status, fetched_at


def sources_status():
    with _lock:
        return list(_cache["sources"]), _cache["fetched_at"]
